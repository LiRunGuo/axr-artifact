/*-------------------------------------------------------------------------
 * axr_resolve.c — projection-insensitive ("resolved") signatures of plan subtrees.
 *
 * Final plans reference columns by position: upper nodes use OUTER_VAR/INNER_VAR.attno into their children's
 * output, scans use the range-table index, index-only scans use INDEX_VAR into the index target list. These
 * positions change whenever any node below projects a different column set, which defeats matching. Here every
 * column reference is resolved bottom-up into an expression over base columns, written as Var(varno = position of
 * the scan in the subtree's pre-order, varattno = base attribute). The canonical description of the subtree then
 * contains, per supported node type, only semantic fields (relations, quals, join/hash/merge clauses, grouping and
 * sort keys as resolved expressions, strategies, limits) and never the target lists; the output columns are
 * described separately so that a cached result can serve any request whose columns it contains.
 *
 * Parameterized nested loops: a NestLoop passes values of its outer row to its inner side as PARAM_EXEC params
 * (e.g. an inner index scan on the join key). While resolving the inner side, each such param is replaced by the
 * resolved expression of the outer column it carries, so the inner description states the join semantics and the
 * NestLoop as a whole has no external dependency. The inner subtree alone stays uncacheable (its extParam).
 *
 * Sub-queries: a correlated SubPlan in an expression is replaced by a node naming the hash of the sub-plan's own
 * resolved description (resolved with its input params bound to the resolved outer arguments) and carrying its
 * resolved arguments and test expression; an InitPlan param is replaced by a node naming its sub-plan's hash; a
 * CteScan names the hash of its CTE plan; a SubqueryScan maps its columns to the sub-plan's resolved outputs; an
 * Append (UNION ALL) exposes its columns as pseudo base columns of its own position and describes every branch
 * including its outputs.
 *-------------------------------------------------------------------------
 */
#include "postgres.h"

#include "common/hashfn.h"
#include "lib/stringinfo.h"
#include "miscadmin.h"
#include "nodes/makefuncs.h"
#include "nodes/nodeFuncs.h"
#include "nodes/plannodes.h"
#include "parser/parsetree.h"

#include "axr.h"

typedef struct ResolveCtx
{
	List	   *rtable;
	const AxrStmtCtx *sc;
	int			depth;			/* nesting of sub-plans being resolved */
	List	   *init_ids;		/* resolved InitPlan params (cache) ... */
	List	   *init_exprs;		/* ... and their marker nodes */
	Bitmapset  *allowed;		/* PARAM_EXEC ids internal to the subtree (rescan params of enclosed Gathers) */
	int			nscan;			/* scans seen so far (pre-order position) */
	StringInfo	desc;
	StringInfo	rels;
	bool		ok;
	AxrFail		fail;			/* first reason the subtree was found uncacheable */
	List	   *bound_ids;		/* PARAM_EXEC ids set by enclosing NestLoops (int list) ... */
	List	   *bound_exprs;	/* ... and the resolved outer expressions they carry */
	StringInfo	nested;			/* "<hex>:<len>:<text>" of every nested sub-plan resolved (AxrDesc) ... */
	List	   *nested_seen;	/* ... and the same entries as a list, to record each once */
}			ResolveCtx;

typedef struct VarMap
{
	List	   *outer_tl;		/* resolved output expressions of the outer child */
	List	   *inner_tl;		/* ... of the inner child */
	List	   *index_tl;		/* resolved index target list (IndexOnlyScan) */
	Index		scanrelid;		/* scan-level Vars with this varno ... */
	int			scanpos;		/* ... become Var(varno = scanpos) */
	bool		ok;
	ResolveCtx *ctx;			/* for NestLoop-bound params */
	Index		subq_relid;		/* SubqueryScan: Vars of this range-table index ... */
	List	   *subq_tl;		/* ... are the sub-plan's resolved outputs */
	int			node_pos;		/* Agg/WindowAgg being mapped: its position, stamped on the Aggref/WindowFunc/
								 * GroupingFunc nodes it computes (count(*) of two Aggs must not look equal) */
}			VarMap;

static List *resolve(Plan *plan, ResolveCtx *ctx);
static void hash_key(const char *data, int len, AxrKey *key);
static void append_expr(StringInfo out, Node *expr);
static Node *varmap_mutator(Node *node, VarMap *m);
static void fail(ResolveCtx *ctx, AxrFail why);
static void vfail(VarMap *m, AxrFail why);
static void describe_bitmap(Plan *p, Index relid, VarMap *m, ResolveCtx *ctx);

/*
 * Resolve sub-plan `plan_id` on its own (fresh scan numbering), with its input params bound to the given resolved
 * expressions; returns the hash (hex) of its relations, description and resolved outputs, or NULL.
 */
static char *
resolve_nested(ResolveCtx *ctx, int plan_id, List *param_ids, List *param_exprs)
{
	StringInfoData d,
				r;
	StringInfo	sd = ctx->desc,
				sr = ctx->rels;
	int			sn = ctx->nscan;
	List	   *sbi = ctx->bound_ids,
			   *sbe = ctx->bound_exprs,
			   *tl;
	Bitmapset  *sa = ctx->allowed;
	Plan	   *sub;
	AxrKey		k;
	char	   *h;
	ListCell   *lc;

	if (!ctx->ok)
		return NULL;
	if (ctx->sc == NULL || plan_id < 1 || plan_id > list_length(ctx->sc->subplans) || ctx->depth >= 8 ||
		(sub = list_nth(ctx->sc->subplans, plan_id - 1)) == NULL)
	{
		fail(ctx, AXR_FAIL_SUBPLAN);
		return NULL;
	}
	initStringInfo(&d);
	initStringInfo(&r);
	ctx->desc = &d;
	ctx->rels = &r;
	ctx->nscan = 0;
	ctx->bound_ids = list_copy(param_ids);
	ctx->bound_exprs = list_copy(param_exprs);
	ctx->allowed = bms_copy(ctx->sc->init_params);
	foreach(lc, param_ids)
		ctx->allowed = bms_add_member(ctx->allowed, lfirst_int(lc));
	ctx->depth++;
	tl = resolve(sub, ctx);
	ctx->depth--;
	ctx->desc = sd;
	ctx->rels = sr;
	ctx->nscan = sn;
	ctx->bound_ids = sbi;
	ctx->bound_exprs = sbe;
	ctx->allowed = sa;
	if (!ctx->ok)
		return NULL;
	appendStringInfoString(sr, r.data);	/* the statement uses these relations too */
	appendStringInfo(&r, "|%s|out:", d.data);
	foreach(lc, tl)
	{
		append_expr(&r, lfirst(lc));
		appendStringInfoChar(&r, ',');
	}
	hash_key(r.data, r.len, &k);
	h = psprintf("%016llx%016llx", (unsigned long long) k.h1, (unsigned long long) k.h2);
	if (ctx->nested)
	{
		String	   *entry = makeString(psprintf("%s:%d:%s", h, r.len, r.data));

		if (!list_member(ctx->nested_seen, entry))
		{
			ctx->nested_seen = lappend(ctx->nested_seen, entry);
			appendStringInfoString(ctx->nested, strVal(entry));
		}
	}
	return h;
}

/* the marker standing for the value of InitPlan param `paramid`, or NULL */
static Node *
initplan_marker(ResolveCtx *ctx, int paramid)
{
	ListCell   *li,
			   *le,
			   *lc;

	forboth(li, ctx->init_ids, le, ctx->init_exprs)
		if (lfirst_int(li) == paramid)
			return (Node *) copyObject(lfirst(le));
	if (ctx->sc == NULL)
		return NULL;
	foreach(lc, ctx->sc->initplans)
	{
		SubPlan    *sp = lfirst(lc);
		SubPlan    *mk;
		char	   *h;

		if (!list_member_int(sp->setParam, paramid))
			continue;
		if (sp->parParam != NIL || list_length(sp->setParam) != 1)
			return NULL;
		h = resolve_nested(ctx, sp->plan_id, NIL, NIL);
		if (h == NULL)
			return NULL;
		mk = copyObject(sp);
		mk->testexpr = NULL;
		mk->paramIds = mk->setParam = mk->parParam = mk->args = NIL;
		mk->plan_id = 0;
		mk->plan_name = psprintf("init:%s", h);
		mk->startup_cost = mk->per_call_cost = 0;
		mk->parallel_safe = false;
		ctx->init_ids = lappend_int(ctx->init_ids, paramid);
		ctx->init_exprs = lappend(ctx->init_exprs, mk);
		return (Node *) copyObject(mk);
	}
	return NULL;
}

/* replace the sub-plan's output params in a test expression by positional placeholders (-1, -2, ...) */
static Node *
placeholder_mutator(Node *node, List *ids)
{
	if (node == NULL)
		return NULL;
	if (IsA(node, Param) && ((Param *) node)->paramkind == PARAM_EXEC &&
		list_member_int(ids, ((Param *) node)->paramid))
	{
		Param	   *p = (Param *) copyObject(node);
		int			i = 0;
		ListCell   *lc;

		foreach(lc, ids)
		{
			i++;
			if (lfirst_int(lc) == ((Param *) node)->paramid)
				break;
		}
		p->paramid = -i;
		p->location = -1;
		return (Node *) p;
	}
	return expression_tree_mutator(node, placeholder_mutator, ids);
}

/* a correlated SubPlan inside an expression: resolved arguments + hash of the resolved sub-plan */
static Node *
resolve_subplan_expr(SubPlan *sp, VarMap *m)
{
	List	   *args = NIL;
	ListCell   *lc;
	SubPlan    *out;
	char	   *h;

	if (sp->setParam != NIL || list_length(sp->args) != list_length(sp->parParam))
	{
		vfail(m, AXR_FAIL_SUBPLAN);
		return (Node *) sp;
	}
	foreach(lc, sp->args)
		args = lappend(args, varmap_mutator(copyObject(lfirst(lc)), m));
	if (!m->ok)
		return (Node *) sp;
	h = resolve_nested(m->ctx, sp->plan_id, sp->parParam, args);
	if (h == NULL)
	{
		m->ok = false;
		return (Node *) sp;
	}
	out = copyObject(sp);
	out->testexpr = sp->testexpr ? varmap_mutator(placeholder_mutator(copyObject(sp->testexpr), sp->paramIds), m)
		: NULL;
	out->args = args;
	out->paramIds = out->setParam = out->parParam = NIL;
	out->plan_id = 0;
	out->plan_name = psprintf("sub:%s", h);
	out->startup_cost = out->per_call_cost = 0;
	out->parallel_safe = false;
	return (Node *) out;
}

static void
fail(ResolveCtx *ctx, AxrFail why)
{
	if (ctx && ctx->ok)
		ctx->fail = why;
	if (ctx)
		ctx->ok = false;
}

static void
vfail(VarMap *m, AxrFail why)
{
	if (m->ok && m->ctx && m->ctx->ok)
		m->ctx->fail = why;
	m->ok = false;
}

static Node *
varmap_mutator(Node *node, VarMap *m)
{
	if (node == NULL)
		return NULL;
	if (IsA(node, Var))
	{
		Var		   *v = (Var *) node;
		List	   *tl = NIL;

		if (v->varlevelsup != 0)
		{
			vfail(m, AXR_FAIL_EXPR);
			return node;
		}
		if (v->varno == OUTER_VAR)
			tl = m->outer_tl;
		else if (v->varno == INNER_VAR)
			tl = m->inner_tl;
		else if (v->varno == INDEX_VAR)
			tl = m->index_tl;
		else if (m->subq_relid > 0 && v->varno == m->subq_relid)
			tl = m->subq_tl;
		else if (m->scanrelid > 0 && v->varno == m->scanrelid)
		{
			Var		   *nv = (Var *) copyObject(v);

			nv->varno = m->scanpos;
			nv->varnosyn = 0;
			nv->varattnosyn = 0;
			nv->varnullingrels = NULL;
			nv->location = -1;
			return (Node *) nv;
		}
		else
		{
			vfail(m, AXR_FAIL_OTHER);
			return node;
		}
		if (v->varattno < 1 || v->varattno > list_length(tl))
		{
			vfail(m, AXR_FAIL_OTHER);
			return node;
		}
		return (Node *) copyObject(list_nth(tl, v->varattno - 1));
	}
	if (IsA(node, Param) && ((Param *) node)->paramkind == PARAM_EXEC && ((Param *) node)->paramid < 0)
		return (Node *) copyObject(node);	/* placeholder for a sub-plan output (see resolve_subplan_expr) */
	if (IsA(node, Param) && ((Param *) node)->paramkind == PARAM_EXEC && m->ctx)
	{
		ListCell   *li,
				   *le;
		Node	   *found = NULL;

		/* the innermost binding wins (PostgreSQL reuses a param slot for the same outer Var) */
		forboth(li, m->ctx->bound_ids, le, m->ctx->bound_exprs)
			if (lfirst_int(li) == ((Param *) node)->paramid)
				found = lfirst(le);
		if (found)
			return (Node *) copyObject(found);
		found = (m->ctx->sc && m->ctx->sc->full) ? initplan_marker(m->ctx, ((Param *) node)->paramid) : NULL;
		if (found)
			return found;
		vfail(m, AXR_FAIL_PARAM);
		return node;
	}
	if (IsA(node, SubPlan) && m->ctx && m->ctx->sc && m->ctx->sc->full)
		return resolve_subplan_expr((SubPlan *) node, m);
	if (IsA(node, SubPlan) || IsA(node, AlternativeSubPlan))
	{
		vfail(m, AXR_FAIL_SUBPLAN);
		return node;
	}
	if (IsA(node, Aggref) && m->node_pos > 0)
	{
		Aggref	   *a = (Aggref *) expression_tree_mutator(node, varmap_mutator, m);

		a->aggno = a->aggtransno = m->node_pos;
		return (Node *) a;
	}
	if (IsA(node, GroupingFunc) && m->ctx && m->ctx->sc && m->ctx->sc->full)
	{
		/* GROUPING(...): its semantics are the grouped input columns it tests, in order */
		GroupingFunc *g = (GroupingFunc *) copyObject(node);
		ListCell   *lc;

		g->args = NIL;
		foreach(lc, ((GroupingFunc *) node)->cols)
		{
			int			attno = lfirst_int(lc);

			if (attno < 1 || attno > list_length(m->outer_tl))
			{
				vfail(m, AXR_FAIL_EXPR);
				return node;
			}
			g->args = lappend(g->args, copyObject(list_nth(m->outer_tl, attno - 1)));
		}
		g->refs = g->cols = NIL;
		g->location = -1;
		g->agglevelsup = m->node_pos;	/* which Agg's grouping it reports */
		return (Node *) g;
	}
	if (IsA(node, WindowFunc) && m->ctx && m->ctx->sc && m->ctx->sc->full)
	{
		WindowFunc *w = (WindowFunc *) expression_tree_mutator(node, varmap_mutator, m);

		w->winref = m->node_pos;	/* the WindowAgg computing it (query-specific winref replaced) */
		return (Node *) w;
	}
	if (IsA(node, Param) || IsA(node, PlaceHolderVar) || IsA(node, GroupingFunc) || IsA(node, WindowFunc))
	{
		vfail(m, IsA(node, Param) ? AXR_FAIL_PARAM : AXR_FAIL_EXPR);
		return node;
	}
	return expression_tree_mutator(node, varmap_mutator, m);
}

static Node *
map_expr(Node *expr, VarMap *m)
{
	return varmap_mutator(copyObject(expr), m);
}

/* resolved expressions of a target list */
static List *
map_tlist(List *tlist, VarMap *m)
{
	List	   *out = NIL;
	ListCell   *lc;

	foreach(lc, tlist)
		out = lappend(out, map_expr((Node *) ((TargetEntry *) lfirst(lc))->expr, m));
	return out;
}

/* nodeToString with position-only fields removed (location, varnullingrels, per-node aggregate numbering) */
static void
append_expr(StringInfo out, Node *expr)
{
	static const char *const blank[] = {":location ", ":varnullingrels ", NULL};
	char	   *s = nodeToString(expr);
	char	   *p = s;

	while (*p)
	{
		bool		skipped = false;

		for (int i = 0; blank[i]; i++)
		{
			size_t		n = strlen(blank[i]);

			if (strncmp(p, blank[i], n) == 0)
			{
				const char *v = p + n;
				int			depth = 0;

				appendBinaryStringInfo(out, p, n);
				appendStringInfoChar(out, '_');
				/* skip one value token or a balanced (...) group */
				if (*v == '(')
				{
					for (; *v; v++)
					{
						if (*v == '(')
							depth++;
						else if (*v == ')' && --depth == 0)
						{
							v++;
							break;
						}
					}
				}
				else
					while (*v && *v != ' ' && *v != ')' && *v != '}')
						v++;
				p = (char *) v;
				skipped = true;
				break;
			}
		}
		if (!skipped)
			appendStringInfoChar(out, *p++);
	}
	pfree(s);
}

static void
append_cols(StringInfo out, const char *label, List *child_tl, int n, AttrNumber *idx, ResolveCtx *ctx)
{
	appendStringInfo(out, " %s[", label);
	for (int i = 0; i < n; i++)
	{
		if (idx[i] < 1 || idx[i] > list_length(child_tl))
		{
			ctx->ok = false;
			return;
		}
		append_expr(out, list_nth(child_tl, idx[i] - 1));
		appendStringInfoChar(out, ',');
	}
	appendStringInfoChar(out, ']');
}

static void
append_oids(StringInfo out, const char *label, int n, Oid *oids)
{
	appendStringInfo(out, " %s[", label);
	for (int i = 0; oids && i < n; i++)
		appendStringInfo(out, "%u,", oids[i]);
	appendStringInfoChar(out, ']');
}

static void
append_bools(StringInfo out, const char *label, int n, bool *b)
{
	appendStringInfo(out, " %s[", label);
	for (int i = 0; b && i < n; i++)
		appendStringInfoChar(out, b[i] ? 't' : 'f');
	appendStringInfoChar(out, ']');
}

static void
append_qual(StringInfo out, const char *label, List *qual, VarMap *m)
{
	appendStringInfo(out, " %s=", label);
	append_expr(out, map_expr((Node *) qual, m));
}

static List *resolve(Plan *plan, ResolveCtx *ctx);

/* scan nodes: the relation, its quals, index choice/direction (order is part of the result) */
static List *
resolve_scan(Plan *plan, ResolveCtx *ctx)
{
	Scan	   *scan = (Scan *) plan;
	VarMap		m = {NIL, NIL, NIL, scan->scanrelid, 0, true, ctx};
	List	   *tl;

	if (scan->scanrelid < 1 || scan->scanrelid > list_length(ctx->rtable))
	{
		fail(ctx, AXR_FAIL_OTHER);
		return NIL;
	}
	m.scanpos = ++ctx->nscan;
	if (!IsA(plan, CteScan))
		appendStringInfo(ctx->rels, "r%u;", rt_fetch(scan->scanrelid, ctx->rtable)->relid);
	appendStringInfo(ctx->desc, "{SCAN%d pos=%d", (int) nodeTag(plan), m.scanpos);
	switch (nodeTag(plan))
	{
		case T_SeqScan:
			break;
		case T_CteScan:
			{
				/* a CTE referenced more than once: the scan reads the CTE plan's result */
				char	   *h = resolve_nested(ctx, ((CteScan *) plan)->ctePlanId, NIL, NIL);

				if (h == NULL)
					return NIL;
				appendStringInfo(ctx->desc, " cte=%s", h);
				break;
			}
		case T_IndexScan:
			{
				IndexScan  *is = (IndexScan *) plan;

				appendStringInfo(ctx->desc, " idx=%u dir=%d", is->indexid, (int) is->indexorderdir);
				append_qual(ctx->desc, "iq", is->indexqualorig, &m);
				append_qual(ctx->desc, "iob", is->indexorderbyorig, &m);
				break;
			}
		case T_IndexOnlyScan:
			{
				IndexOnlyScan *ios = (IndexOnlyScan *) plan;

				m.index_tl = map_tlist(ios->indextlist, &m);
				appendStringInfo(ctx->desc, " idx=%u dir=%d", ios->indexid, (int) ios->indexorderdir);
				append_qual(ctx->desc, "iq", ios->indexqual, &m);
				append_qual(ctx->desc, "rq", ios->recheckqual, &m);
				append_qual(ctx->desc, "iob", ios->indexorderby, &m);
				break;
			}
		case T_BitmapHeapScan:
			{
				BitmapHeapScan *bh = (BitmapHeapScan *) plan;

				describe_bitmap(plan->lefttree, scan->scanrelid, &m, ctx);
				if (!ctx->ok)
					return NIL;
				append_qual(ctx->desc, "bq", bh->bitmapqualorig, &m);
				break;
			}
		default:
			fail(ctx, AXR_FAIL_NODE);
			return NIL;
	}
	append_qual(ctx->desc, "q", plan->qual, &m);
	appendStringInfoChar(ctx->desc, '}');
	tl = map_tlist(plan->targetlist, &m);
	if (!m.ok)
		ctx->ok = false;
	return tl;
}

/* BitmapIndexScan / BitmapAnd / BitmapOr below a BitmapHeapScan of relation `relid` */
static void
describe_bitmap(Plan *p, Index relid, VarMap *m, ResolveCtx *ctx)
{
	ListCell   *lc;

	if (p == NULL)
	{
		fail(ctx, AXR_FAIL_NODE);
		return;
	}
	if (IsA(p, BitmapIndexScan))
	{
		BitmapIndexScan *bi = (BitmapIndexScan *) p;

		if (bi->scan.scanrelid != relid)
		{
			fail(ctx, AXR_FAIL_NODE);
			return;
		}
		appendStringInfo(ctx->desc, " {BIX idx=%u", bi->indexid);
		append_qual(ctx->desc, "q", bi->indexqualorig, m);
		appendStringInfoChar(ctx->desc, '}');
		return;
	}
	if ((IsA(p, BitmapAnd) || IsA(p, BitmapOr)) && ctx->sc && ctx->sc->full)
	{
		appendStringInfoString(ctx->desc, IsA(p, BitmapAnd) ? " {BAND" : " {BOR");
		foreach(lc, IsA(p, BitmapAnd) ? ((BitmapAnd *) p)->bitmapplans : ((BitmapOr *) p)->bitmapplans)
			describe_bitmap(lfirst(lc), relid, m, ctx);
		appendStringInfoChar(ctx->desc, '}');
		return;
	}
	fail(ctx, AXR_FAIL_NODE);
}

static List *
resolve(Plan *plan, ResolveCtx *ctx)
{
	List	   *outer = NIL,
			   *inner = NIL,
			   *tl;
	VarMap		m = {NIL, NIL, NIL, 0, 0, true, ctx};

	if (!ctx->ok || plan == NULL)
		return NIL;
	/*
	 * External params make the result depend on the context (NestLoop/initplan params). The only params we accept
	 * are rescan params of Gather nodes inside the subtree: parallel-aware nodes depend on their Gather's
	 * rescan_param, which is internal to the Gather subtree and does not change its result.
	 */
	/* InitPlan params (statement-level, uncorrelated) are allowed: references resolve to their sub-plan's hash */
	if (!bms_is_subset(plan->extParam, ctx->allowed))
	{
		fail(ctx, AXR_FAIL_PARAM);
		return NIL;
	}
	if (!ctx->sc->full)
	{
		/* basic coverage (AXR v2): no InitPlans, parameterized NestLoops or the sub-query node types */
		if (plan->initPlan != NIL)
		{
			fail(ctx, AXR_FAIL_INITPLAN);
			return NIL;
		}
		if ((IsA(plan, NestLoop) && ((NestLoop *) plan)->nestParams != NIL))
		{
			fail(ctx, AXR_FAIL_PARAM);
			return NIL;
		}
		switch (nodeTag(plan))
		{
			case T_CteScan:
			case T_SubqueryScan:
			case T_Append:
			case T_MergeAppend:
			case T_Result:
			case T_Memoize:
			case T_Group:
			case T_WindowAgg:
				fail(ctx, AXR_FAIL_NODE);
				return NIL;
			default:
				break;
		}
	}
	switch (nodeTag(plan))
	{
		case T_SeqScan:
		case T_IndexScan:
		case T_IndexOnlyScan:
		case T_BitmapHeapScan:
		case T_CteScan:
			return resolve_scan(plan, ctx);
		case T_SubqueryScan:
			{
				SubqueryScan *sq = (SubqueryScan *) plan;
				VarMap		sm = {NIL, NIL, NIL, 0, 0, true, ctx, sq->scan.scanrelid, NIL};

				appendStringInfo(ctx->desc, "{N%d ", (int) nodeTag(plan));
				sm.subq_tl = resolve(sq->subplan, ctx);
				if (!ctx->ok)
					return NIL;
				append_qual(ctx->desc, "q", plan->qual, &sm);
				appendStringInfoChar(ctx->desc, '}');
				tl = map_tlist(plan->targetlist, &sm);
				if (!sm.ok)
					ctx->ok = false;
				return tl;
			}
		case T_Append:
		case T_MergeAppend:
			{
				/* UNION ALL: describe every branch with its outputs; expose columns as pseudo base columns */
				bool		app = IsA(plan, Append);
				List	   *kids = app ? ((Append *) plan)->appendplans : ((MergeAppend *) plan)->mergeplans;
				ListCell   *lc,
						   *lc2;
				int			pos,
							i = 0;

				if ((app ? ((Append *) plan)->part_prune_info : ((MergeAppend *) plan)->part_prune_info) != NULL)
				{
					fail(ctx, AXR_FAIL_NODE);
					return NIL;
				}
				appendStringInfo(ctx->desc, "{N%d", (int) nodeTag(plan));
				foreach(lc, kids)
				{
					List	   *ktl;

					appendStringInfoString(ctx->desc, " |");
					ktl = resolve(lfirst(lc), ctx);
					if (!ctx->ok)
						return NIL;
					appendStringInfoString(ctx->desc, " out:");
					foreach(lc2, ktl)
					{
						append_expr(ctx->desc, lfirst(lc2));
						appendStringInfoChar(ctx->desc, ',');
					}
				}
				pos = ++ctx->nscan;
				appendStringInfo(ctx->desc, " pos=%d", pos);
				tl = NIL;
				foreach(lc, plan->targetlist)
				{
					Node	   *e = (Node *) ((TargetEntry *) lfirst(lc))->expr;

					tl = lappend(tl, makeVar(pos, ++i, exprType(e), exprTypmod(e), exprCollation(e), 0));
				}
				if (!app)
				{
					MergeAppend *ma = (MergeAppend *) plan;

					append_cols(ctx->desc, "k", tl, ma->numCols, ma->sortColIdx, ctx);
					append_oids(ctx->desc, "op", ma->numCols, ma->sortOperators);
					append_oids(ctx->desc, "coll", ma->numCols, ma->collations);
					append_bools(ctx->desc, "nf", ma->numCols, ma->nullsFirst);
				}
				appendStringInfoChar(ctx->desc, '}');
				return ctx->ok ? tl : NIL;
			}
		default:
			break;
	}

	appendStringInfo(ctx->desc, "{N%d", (int) nodeTag(plan));
	{
		Bitmapset  *saved = ctx->allowed;
		int			rp = -1;

		if (IsA(plan, Gather))
			rp = ((Gather *) plan)->rescan_param;
		else if (IsA(plan, GatherMerge))
			rp = ((GatherMerge *) plan)->rescan_param;
		if (rp >= 0)
			ctx->allowed = bms_add_member(bms_copy(saved), rp);
		outer = resolve(plan->lefttree, ctx);
		if (plan->righttree)
		{
			List	   *saved_ids = ctx->bound_ids,
					   *saved_exprs = ctx->bound_exprs;

			appendStringInfoString(ctx->desc, " |");
			if (IsA(plan, NestLoop) && ((NestLoop *) plan)->nestParams != NIL && ctx->ok)
			{
				/* bind the params this NestLoop passes to its inner side to the outer columns they carry */
				VarMap		om = {outer, NIL, NIL, 0, 0, true, ctx};
				ListCell   *lc;

				ctx->bound_ids = list_copy(saved_ids);
				ctx->bound_exprs = list_copy(saved_exprs);
				foreach(lc, ((NestLoop *) plan)->nestParams)
				{
					NestLoopParam *nlp = lfirst(lc);

					ctx->bound_ids = lappend_int(ctx->bound_ids, nlp->paramno);
					ctx->bound_exprs = lappend(ctx->bound_exprs, map_expr((Node *) nlp->paramval, &om));
					ctx->allowed = bms_add_member(bms_copy(ctx->allowed), nlp->paramno);
				}
				if (!om.ok)
					fail(ctx, AXR_FAIL_OTHER);
			}
			inner = resolve(plan->righttree, ctx);
			ctx->bound_ids = saved_ids;
			ctx->bound_exprs = saved_exprs;
		}
		ctx->allowed = saved;
	}
	if (!ctx->ok)
		return NIL;
	m.outer_tl = outer;
	m.inner_tl = inner;
	if (IsA(plan, Agg) || IsA(plan, WindowAgg))
		m.node_pos = ++ctx->nscan;

	switch (nodeTag(plan))
	{
		case T_NestLoop:
			{
				NestLoop   *nl = (NestLoop *) plan;

				appendStringInfo(ctx->desc, " jt=%d iu=%d", (int) nl->join.jointype, nl->join.inner_unique);
				append_qual(ctx->desc, "jq", nl->join.joinqual, &m);
				break;
			}
		case T_HashJoin:
			{
				HashJoin   *hj = (HashJoin *) plan;

				appendStringInfo(ctx->desc, " jt=%d iu=%d", (int) hj->join.jointype, hj->join.inner_unique);
				append_qual(ctx->desc, "jq", hj->join.joinqual, &m);
				append_qual(ctx->desc, "hc", hj->hashclauses, &m);
				break;
			}
		case T_MergeJoin:
			{
				MergeJoin  *mj = (MergeJoin *) plan;
				int			n = list_length(mj->mergeclauses);

				appendStringInfo(ctx->desc, " jt=%d iu=%d", (int) mj->join.jointype, mj->join.inner_unique);
				append_qual(ctx->desc, "jq", mj->join.joinqual, &m);
				append_qual(ctx->desc, "mc", mj->mergeclauses, &m);
				append_oids(ctx->desc, "mf", n, mj->mergeFamilies);
				append_oids(ctx->desc, "mcoll", n, mj->mergeCollations);
				appendStringInfoString(ctx->desc, " ms[");
				for (int i = 0; i < n; i++)
					appendStringInfo(ctx->desc, "%d,", mj->mergeStrategies[i]);
				appendStringInfoChar(ctx->desc, ']');
				append_bools(ctx->desc, "mnf", n, mj->mergeNullsFirst);
				break;
			}
		case T_Hash:
			{
				Hash	   *h = (Hash *) plan;

				append_qual(ctx->desc, "hk", h->hashkeys, &m);
				break;
			}
		case T_Agg:
			{
				Agg		   *a = (Agg *) plan;
				ListCell   *lc,
						   *lc2;

				if ((a->groupingSets != NIL || a->chain != NIL) && !ctx->sc->full)
				{
					fail(ctx, AXR_FAIL_NODE);
					return NIL;
				}
				appendStringInfo(ctx->desc, " pos=%d st=%d sp=%d", m.node_pos, (int) a->aggstrategy, (int) a->aggsplit);
				append_cols(ctx->desc, "g", outer, a->numCols, a->grpColIdx, ctx);
				append_oids(ctx->desc, "gop", a->numCols, a->grpOperators);
				append_oids(ctx->desc, "gcoll", a->numCols, a->grpCollations);
				/*
				 * Grouping sets: the executor uses each set only through its length (a prefix of grpColIdx), so the
				 * resolved grouping columns plus the set lengths describe them. Chained Aggs (further rollups over
				 * the same input) the same way.
				 */
				if (a->groupingSets != NIL)
				{
					appendStringInfoString(ctx->desc, " gs[");
					foreach(lc, a->groupingSets)
						appendStringInfo(ctx->desc, "%d,", list_length(lfirst(lc)));
					appendStringInfoChar(ctx->desc, ']');
				}
				foreach(lc, a->chain)
				{
					Agg		   *c = lfirst(lc);

					if (!IsA(c, Agg))
					{
						fail(ctx, AXR_FAIL_NODE);
						return NIL;
					}
					appendStringInfo(ctx->desc, " chain{st=%d", (int) c->aggstrategy);
					append_cols(ctx->desc, "g", outer, c->numCols, c->grpColIdx, ctx);
					append_oids(ctx->desc, "gop", c->numCols, c->grpOperators);
					appendStringInfoString(ctx->desc, " gs[");
					foreach(lc2, c->groupingSets)
						appendStringInfo(ctx->desc, "%d,", list_length(lfirst(lc2)));
					appendStringInfoString(ctx->desc, "]}");
				}
				break;
			}
		case T_Sort:
			{
				Sort	   *s = (Sort *) plan;

				append_cols(ctx->desc, "k", outer, s->numCols, s->sortColIdx, ctx);
				append_oids(ctx->desc, "op", s->numCols, s->sortOperators);
				append_oids(ctx->desc, "coll", s->numCols, s->collations);
				append_bools(ctx->desc, "nf", s->numCols, s->nullsFirst);
				break;
			}
		case T_IncrementalSort:
			{
				IncrementalSort *s = (IncrementalSort *) plan;

				appendStringInfo(ctx->desc, " pre=%d", s->nPresortedCols);
				append_cols(ctx->desc, "k", outer, s->sort.numCols, s->sort.sortColIdx, ctx);
				append_oids(ctx->desc, "op", s->sort.numCols, s->sort.sortOperators);
				append_oids(ctx->desc, "coll", s->sort.numCols, s->sort.collations);
				append_bools(ctx->desc, "nf", s->sort.numCols, s->sort.nullsFirst);
				break;
			}
		case T_Unique:
			{
				Unique	   *u = (Unique *) plan;

				append_cols(ctx->desc, "u", outer, u->numCols, u->uniqColIdx, ctx);
				append_oids(ctx->desc, "uop", u->numCols, u->uniqOperators);
				append_oids(ctx->desc, "ucoll", u->numCols, u->uniqCollations);
				break;
			}
		case T_Material:
		case T_Memoize:			/* a cache in front of a parameterized inner side: same rows as its child */
			break;
		case T_Group:
			{
				Group	   *g = (Group *) plan;

				append_cols(ctx->desc, "g", outer, g->numCols, g->grpColIdx, ctx);
				append_oids(ctx->desc, "gop", g->numCols, g->grpOperators);
				append_oids(ctx->desc, "gcoll", g->numCols, g->grpCollations);
				break;
			}
		case T_WindowAgg:
			{
				/* window functions in the target list carry winref; the window definition is described here */
				WindowAgg  *w = (WindowAgg *) plan;

				appendStringInfo(ctx->desc, " pos=%d fo=%d top=%d", m.node_pos, w->frameOptions, (int) w->topWindow);
				append_cols(ctx->desc, "p", outer, w->partNumCols, w->partColIdx, ctx);
				append_oids(ctx->desc, "pop", w->partNumCols, w->partOperators);
				append_oids(ctx->desc, "pcoll", w->partNumCols, w->partCollations);
				append_cols(ctx->desc, "o", outer, w->ordNumCols, w->ordColIdx, ctx);
				append_oids(ctx->desc, "oop", w->ordNumCols, w->ordOperators);
				append_oids(ctx->desc, "ocoll", w->ordNumCols, w->ordCollations);
				append_qual(ctx->desc, "so", (List *) w->startOffset, &m);
				append_qual(ctx->desc, "eo", (List *) w->endOffset, &m);
				appendStringInfo(ctx->desc, " sir=%u eir=%u irc=%u ira=%d irnf=%d", w->startInRangeFunc,
								 w->endInRangeFunc, w->inRangeColl, (int) w->inRangeAsc, (int) w->inRangeNullsFirst);
				append_qual(ctx->desc, "rc", w->runConditionOrig, &m);
				break;
			}
		case T_Result:
			append_qual(ctx->desc, "cq", (List *) ((Result *) plan)->resconstantqual, &m);
			break;
		case T_Gather:
			appendStringInfo(ctx->desc, " sc=%d", ((Gather *) plan)->single_copy);
			break;
		case T_GatherMerge:
			{
				GatherMerge *g = (GatherMerge *) plan;

				append_cols(ctx->desc, "k", outer, g->numCols, g->sortColIdx, ctx);
				append_oids(ctx->desc, "op", g->numCols, g->sortOperators);
				append_oids(ctx->desc, "coll", g->numCols, g->collations);
				append_bools(ctx->desc, "nf", g->numCols, g->nullsFirst);
				break;
			}
		case T_Limit:
			{
				Limit	   *l = (Limit *) plan;

				appendStringInfo(ctx->desc, " lo=%d", (int) l->limitOption);
				append_qual(ctx->desc, "off", (List *) l->limitOffset, &m);
				append_qual(ctx->desc, "cnt", (List *) l->limitCount, &m);
				if (l->uniqNumCols > 0)
					append_cols(ctx->desc, "ties", outer, l->uniqNumCols, l->uniqColIdx, ctx);
				break;
			}
		default:
			fail(ctx, AXR_FAIL_NODE);	/* Result, Append, SubqueryScan, WindowAgg, SetOp, ...: not supported */
			return NIL;
	}
	append_qual(ctx->desc, "q", plan->qual, &m);
	appendStringInfoChar(ctx->desc, '}');
	tl = map_tlist(plan->targetlist, &m);
	if (!m.ok)
		ctx->ok = false;
	return tl;
}

static void
hash_key(const char *data, int len, AxrKey *key)
{
	key->h1 = hash_bytes_extended((const unsigned char *) data, len, UINT64CONST(0x5bd1e9955bd1e995));
	key->h2 = hash_bytes_extended((const unsigned char *) data, len, UINT64CONST(0x27d4eb2f165667c5));
}

bool
axr_resolve_subtree(Plan *plan, const AxrStmtCtx *sc, AxrSig *sig, AxrDesc *full, AxrFail *why)
{
	StringInfoData desc,
				rels,
				all,
				nested;
	ResolveCtx	ctx;
	List	   *tl;
	ListCell   *lc;
	int			i = 0;

	initStringInfo(&desc);
	initStringInfo(&rels);
	ctx.rtable = sc->rtable;
	ctx.sc = sc;
	ctx.depth = 0;
	ctx.init_ids = NIL;
	ctx.init_exprs = NIL;
	ctx.allowed = sc->full ? bms_copy(sc->init_params) : NULL;
	ctx.nscan = 0;
	ctx.desc = &desc;
	ctx.rels = &rels;
	ctx.ok = true;
	ctx.bound_ids = NIL;
	ctx.bound_exprs = NIL;
	ctx.fail = AXR_FAIL_OTHER;
	ctx.nested = NULL;
	ctx.nested_seen = NIL;
	if (full)
	{
		initStringInfo(&nested);
		ctx.nested = &nested;
	}
	tl = resolve(plan, &ctx);
	if (!ctx.ok || list_length(tl) > AXR_MAX_COLS)
	{
		if (why)
			*why = ctx.ok ? AXR_FAIL_COLS : ctx.fail;
		return false;
	}

	initStringInfo(&all);
	appendStringInfo(&all, "db%u|%s|%s", MyDatabaseId, rels.data, desc.data);
	hash_key(all.data, all.len, &sig->core);
	sig->ncols = list_length(tl);
	foreach(lc, tl)
	{
		Node	   *e = lfirst(lc);
		StringInfoData c;

		initStringInfo(&c);
		append_expr(&c, e);
		sig->col_hash[i] = hash_bytes_extended((const unsigned char *) c.data, c.len, UINT64CONST(0x9e3779b97f4a7c15));
		sig->col_type[i] = exprType(e);
		sig->col_typmod[i] = exprTypmod(e);
		sig->col_coll[i] = exprCollation(e);
		if (full)
			full->col[i] = psprintf("%s|%u:%d:%u", c.data, sig->col_type[i], sig->col_typmod[i], sig->col_coll[i]);
		pfree(c.data);
		i++;
	}
	if (full)
	{
		full->core = all.data;
		full->ncols = sig->ncols;
		full->nested = nested.data;
	}
	return true;
}

void
axr_variant_key(const AxrSig *sig, AxrKey *key)
{
	StringInfoData b;

	initStringInfo(&b);
	appendStringInfo(&b, "%016llx%016llx|", (unsigned long long) sig->core.h1, (unsigned long long) sig->core.h2);
	for (int i = 0; i < sig->ncols; i++)
		appendStringInfo(&b, "%016llx:%u:%d:%u;", (unsigned long long) sig->col_hash[i], sig->col_type[i],
						 sig->col_typmod[i], sig->col_coll[i]);
	hash_key(b.data, b.len, key);
	pfree(b.data);
}
