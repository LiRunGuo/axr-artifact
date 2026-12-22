/* axr.h — shared declarations of the AXR extension */
#ifndef AXR_H
#define AXR_H

#include "postgres.h"
#include "nodes/pg_list.h"
#include "nodes/plannodes.h"

#define AXR_MAX_COLS 64

typedef struct AxrKey
{
	uint64		h1;
	uint64		h2;
}			AxrKey;

/*
 * Resolved signature of a plan subtree. `core` identifies WHAT is computed (relations, filters, joins, grouping,
 * ordering, limits) with every column reference resolved to (scan position, base attribute) — independent of which
 * columns each node happens to project. `cols` describe the subtree's output columns in the same resolved form.
 */
typedef struct AxrSig
{
	AxrKey		core;
	int			ncols;
	uint64		col_hash[AXR_MAX_COLS];
	Oid			col_type[AXR_MAX_COLS];
	int32		col_typmod[AXR_MAX_COLS];
	Oid			col_coll[AXR_MAX_COLS];
}			AxrSig;

/*
 * Full text of a signature, compared on every hit so that equal hashes need not mean equal descriptions: the core
 * description, each output column's description with its type, typmod and collation, and the description of every
 * nested sub-plan that these texts reference by hash, as "<32 hex digits>:<length>:<text>" entries.
 */
typedef struct AxrDesc
{
	char	   *core;
	int			ncols;
	char	   *col[AXR_MAX_COLS];
	char	   *nested;
}			AxrDesc;

/* why a subtree could not be signed (diagnostics) */
typedef enum
{
	AXR_FAIL_PARAM,				/* depends on a param set outside the subtree */
	AXR_FAIL_SUBPLAN,			/* correlated sub-query (SubPlan) in an expression */
	AXR_FAIL_INITPLAN,			/* uncorrelated sub-query evaluated as an InitPlan */
	AXR_FAIL_NODE,				/* unsupported plan node */
	AXR_FAIL_EXPR,				/* unsupported expression (PlaceHolderVar, window/grouping function, outer ref) */
	AXR_FAIL_COLS,				/* more than AXR_MAX_COLS output columns */
	AXR_FAIL_OTHER
}			AxrFail;
#define AXR_NFAIL 7

/* statement-level context for resolving sub-queries */
typedef struct AxrStmtCtx
{
	List	   *rtable;
	List	   *subplans;		/* PlannedStmt->subplans */
	List	   *initplans;		/* every initPlan SubPlan of the statement (uncorrelated sub-queries, CTEs) */
	Bitmapset  *init_params;	/* their setParam ids */
	bool		full;			/* axr.coverage = full: parameterized NestLoops, sub-queries, CTEs, Append, ... */
}			AxrStmtCtx;

/*
 * Returns false if the subtree is not cacheable (unsupported node/expression, params, too many columns). If `desc`
 * is not NULL, it receives the texts that the signature hashes.
 */
extern bool axr_resolve_subtree(Plan *plan, const AxrStmtCtx *sc, AxrSig *sig, AxrDesc *desc, AxrFail *why);

/* key of one materialized variant: core + its column list */
extern void axr_variant_key(const AxrSig *sig, AxrKey *key);

#endif
