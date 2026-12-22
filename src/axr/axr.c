/*-------------------------------------------------------------------------
 * axr.c — Agentic eXecution Reuse: cross-session reuse of plan-subtree results in PostgreSQL.
 *
 * planner_hook: after standard planning, every eligible plan subtree gets a canonical signature
 * (nodeToString with query-specific fields blanked + relation OIDs + database OID). A subtree whose
 * signature has a READY entry in the shared cache is replaced by an "AXR Reuse" CustomScan that streams
 * the materialized tuples from a file (the original subtree is kept as a fallback child). Admitted subtrees
 * without an entry are wrapped by an "AXR Store" CustomScan that passes tuples through and writes them to
 * a file; the entry is published only if the subtree was fully consumed.
 *
 * In-flight sharing (axr.inflight): an entry is visible from the moment a backend claims it. A planner that finds
 * a matching entry still BUILDING plans a Reuse; at executor start the Reuse waits (condition variable) until the
 * build is published and then reads the file, or runs its fallback subtree if the build was discarded. A Store
 * that finds its key claimed by another backend at its first execution likewise waits and then serves the file.
 * Only backends that own no build wait, so waits cannot deadlock.
 *
 * Admission (axr.policy=cost): a subtree is materialized only if its estimated cost per estimated output byte is
 * at least axr.min_density, and a finished build is kept only if its measured build time is at least
 * axr.admit_ratio x the time to read it back (axr.read_ms_per_mb); otherwise the key is remembered as REJECTED.
 *
 * Modes (axr.mode): off | stmt (root node only: statement-level exact result cache, baseline) |
 *                   subplan (any eligible subtree).
 * Requires shared_preload_libraries = 'axr'. Writes: a transaction that writes (DML, data-modifying CTE, DDL or
 * other non-read utility) clears the cache when its first write starts and again when it ends, and AXR is off
 * (no reuse, no store) for every statement planned while any writing transaction is open, for statements whose
 * snapshot does not see one of the most recently ended writers, and in REPEATABLE READ / SERIALIZABLE transactions.
 * Builds that span a clear are discarded at publish (their entry is gone).
 * With axr.invalidation = table (PLAN_E14.md, T1) a writing statement registers only the relations it modifies:
 * entries are removed only if they depend on one of them (every entry records the relations of the statement that
 * built it), and statements are restricted only if they read such a relation. Utility commands, writes to
 * partitioned or inherited tables, writes whose targets are unknown and overflows of the fixed tables fall back to
 * the global behaviour above.
 *-------------------------------------------------------------------------
 */
#include "postgres.h"

#include <sys/stat.h>
#include <unistd.h>

#include "access/htup_details.h"
#include "access/parallel.h"
#include "access/xact.h"
#include "access/xlog.h"
#include "commands/explain.h"
#include "common/hashfn.h"
#include "executor/executor.h"
#include "executor/tuptable.h"
#include "fmgr.h"
#include "funcapi.h"
#include "lib/stringinfo.h"
#include "miscadmin.h"
#include "nodes/extensible.h"
#include "nodes/makefuncs.h"
#include "nodes/nodeFuncs.h"
#include "nodes/plannodes.h"
#include "optimizer/cost.h"
#include "optimizer/optimizer.h"
#include "optimizer/planner.h"
#include "parser/parsetree.h"
#include "portability/instr_time.h"
#include "storage/condition_variable.h"
#include "storage/fd.h"
#include "storage/ipc.h"
#include "storage/lwlock.h"
#include "storage/shmem.h"
#include "utils/snapmgr.h"
#include "tcop/utility.h"
#include "utils/builtins.h"
#include "utils/lsyscache.h"
#include "catalog/pg_class.h"
#include "catalog/pg_inherits.h"
#include "utils/guc.h"
#include "utils/memutils.h"
#include "utils/timestamp.h"
#include "utils/wait_event.h"

#include "axr.h"

PG_MODULE_MAGIC;

#define AXR_MAX_VARIANTS 8
#define AXR_ENTRY_RELS 16		/* relations recorded per entry; more: the entry depends on every relation */
#define AXR_REL_SLOTS 128		/* relations with per-relation writer state (axr.invalidation = table) */
#define AXR_REL_RING 16			/* ring of the most recently ended writers, per relation */
#define AXR_XACT_RELS 32		/* relations one transaction may register before falling back to global */

/* ---------------- GUCs ---------------- */
typedef enum
{
	AXR_MODE_OFF,
	AXR_MODE_STMT,
	AXR_MODE_SUBPLAN
}			AxrMode;

typedef enum
{
	AXR_POLICY_ALL,				/* admit every eligible subtree; LRU within the budget */
	AXR_POLICY_COST				/* admit only results that are cheaper to read back than to recompute */
}			AxrPolicy;

static const struct config_enum_entry axr_policy_options[] = {
	{"all", AXR_POLICY_ALL, false},
	{"cost", AXR_POLICY_COST, false},
	{NULL, 0, false}
};

static const struct config_enum_entry axr_mode_options[] = {
	{"off", AXR_MODE_OFF, false},
	{"stmt", AXR_MODE_STMT, false},
	{"subplan", AXR_MODE_SUBPLAN, false},
	{NULL, 0, false}
};

static int	axr_mode = AXR_MODE_OFF;
static double axr_min_cost = 10000.0;	/* admit subtrees with estimated total cost >= this */
static int	axr_budget_mb = 4096;
static int	axr_max_entries = 8192;	/* shared hash size (PGC_POSTMASTER) */
static char *axr_task = NULL;		/* task tag set by the agent harness */
static bool axr_verbose = false;
static bool axr_event_log = false;	/* append P(ublish)/H(it)/E(vict) events to $PGDATA/axr_events.csv */
static int	axr_policy = AXR_POLICY_COST;
static int	axr_max_entry_mb = 0;	/* 0 = no cap; else results above this are not kept (and not retried) */
static int	axr_evict = 0;			/* 0 = lru, 1 = gdsf (benefit per byte x frequency, with aging) */
static const struct config_enum_entry axr_evict_options[] = {
	{"lru", 0, false},
	{"gdsf", 1, false},
	{NULL, 0, false}
};
static double axr_min_density = 1e-3;	/* cost policy, planning: estimated cost per estimated output byte */
static double axr_read_ms_per_mb = 1.0;	/* cost policy: measured cost of reading a materialized result */
static double axr_admit_ratio = 2.0;	/* cost policy, publish: keep if build time >= ratio x read-back time */
static bool axr_superset = true;
static int	axr_invalidation = 0;	/* 0 = global (clear all on any write), 1 = table (T1) */
static const struct config_enum_entry axr_invalidation_options[] = {
	{"global", 0, false},
	{"table", 1, false},
	{NULL, 0, false}
};
static int	axr_coverage = 1;		/* 0 = basic (v2: no parameterized plans / sub-queries), 1 = full */
static const struct config_enum_entry axr_coverage_options[] = {
	{"basic", 0, false},
	{"full", 1, false},
	{NULL, 0, false}
};	/* reuse an entry whose columns are a superset/permutation of the needed ones */
static bool axr_inflight = true;	/* reuse results that another backend is still building (wait for them) */
static int	axr_wait_timeout_ms = 300000;	/* give up waiting for an in-flight build after this long (0 = never) */
static bool axr_test_desc_mismatch = false;	/* tests: treat every description comparison as a mismatch */

/* ---------------- shared state ---------------- */
typedef enum
{
	AXR_BUILDING,
	AXR_READY,
	AXR_REJECTED,				/* built once, not worth keeping (cost policy): remembered so it is not rebuilt */
	AXR_GHOST					/* evicted: metadata kept (no file) so later requests are visible ("ghost hits") */
}			AxrEntryState;

typedef struct AxrEntry
{
	AxrKey		key;			/* variant key (core + column list): must be first */
	AxrSig		sig;			/* resolved core + output column descriptions */
	AxrEntryState state;
	int			builder_pid;
	uint64		file_id;
	int64		nrows;
	int64		nbytes;
	double		build_ms;
	TimestampTz last_access;
	TimestampTz created;
	int64		hits;
	double		hit_ms_saved;	/* sum over hits of build_ms (work avoided, estimated) */
	double		est_cost;		/* planner's total cost of the subtree */
	double		est_rows;
	int			est_width;
	int			node_tag;
	char		task[64];
	double		prio;			/* GDSF priority (axr.evict = gdsf) */
	int32		nrels;			/* relations of the building statement; -1 = depends on every relation */
	Oid			relids[AXR_ENTRY_RELS];
}			AxrEntry;

/* per-relation writer state (axr.invalidation = table); a slot is recycled only while no writer is open on it */
typedef struct AxrRelWriter
{
	Oid			relid;			/* InvalidOid = free */
	int32		n_open;			/* open transactions that wrote this relation */
	uint32		next;
	TransactionId ring[AXR_REL_RING];	/* xids of the most recently ended (committed) writers of the relation */
}			AxrRelWriter;

#define AXR_WRITER_RING 64

typedef struct AxrShared
{
	LWLock	   *lock;
	uint64		next_file_id;
	int64		total_bytes;
	int64		n_ready;
	int64		stores;			/* published entries */
	int64		store_aborts;	/* builds discarded (sum of the reasons below + errors) */
	int64		abort_partial;	/* not fully consumed (e.g. early-terminating parent) */
	int64		abort_rescan;	/* rescanned while building */
	int64		abort_budget;	/* larger than the budget */
	int64		abort_size;		/* larger than axr.max_entry_mb: key remembered as REJECTED */
	int64		rejected;		/* built but cheaper to recompute than to read back (cost policy) */
	int64		n_ghost;		/* evicted entries whose metadata is kept */
	int64		ghost_hits;		/* plans that asked for an evicted (ghost) result */
	double		gdsf_L;			/* GDSF inflation value: priority of the last victim */
	int64		hits;			/* reuse executions served from a file */
	int64		fallbacks;		/* reuse planned but file gone -> executed original subtree */
	int64		desc_checks;	/* stored results whose description was compared before reading them */
	int64		desc_mismatches;	/* ... that differed (equal hashes, different description): recomputed */
	int64		desc_bytes;		/* bytes of descriptions read for these comparisons */
	double		desc_ms;		/* time spent reading and comparing them */
	int64		evictions;
	double		saved_build_ms;	/* sum of build_ms of hit entries (estimated work avoided) */
	int64		superset_hits;	/* planned reuses that project from a different/larger cached column set */
	int64		waits;			/* waits for an in-flight build of another backend */
	int64		wait_hits;		/* ... that ended with a READY entry (served from its file) */
	double		wait_ms;
	ConditionVariable cv;		/* broadcast whenever a BUILDING entry becomes READY or disappears */
	int32		n_writers;		/* backends with an open transaction that wrote (AXR is off meanwhile) */
	uint32		writer_next;	/* ring of the xids of the most recently ended writers */
	TransactionId writer_xids[AXR_WRITER_RING];
	int64		writer_clears;	/* clears caused by writers (start + end) */
	int64		rel_registrations;	/* relation-level writer registrations (axr.invalidation = table) */
	int64		rel_removed;	/* entries removed by relation-level invalidation */
	int64		global_fallbacks;	/* writes that had to use the global path although axr.invalidation = table */
	AxrRelWriter rels[AXR_REL_SLOTS];
}			AxrShared;

/* resolved core -> variants (READY or BUILDING entries with different column sets) */
typedef struct AxrCoreEntry
{
	AxrKey		key;
	int32		n;
	AxrKey		variants[AXR_MAX_VARIANTS];
}			AxrCoreEntry;
static HTAB *axr_core_hash = NULL;

static AxrShared *axr_shared = NULL;
static HTAB *axr_hash = NULL;

static shmem_request_hook_type prev_shmem_request_hook = NULL;
static shmem_startup_hook_type prev_shmem_startup_hook = NULL;
static planner_hook_type prev_planner_hook = NULL;
static ProcessUtility_hook_type prev_ProcessUtility = NULL;
static ExecutorStart_hook_type prev_ExecutorStart = NULL;

/* builds in progress in this backend, cleaned up on abort */
typedef struct AxrPendingBuild
{
	AxrKey		key;
	char		tmp_path[MAXPGPATH];
}			AxrPendingBuild;
static List *axr_pending = NIL;	/* allocated in TopMemoryContext */

/* ---------------- helpers ---------------- */
static void
axr_dir(char *buf, size_t len)
{
	snprintf(buf, len, "%s/axr", DataDir);
}

static void
axr_file_path(uint64 file_id, char *buf, size_t len, bool tmp)
{
	snprintf(buf, len, "%s/axr/%llu.%s", DataDir, (unsigned long long) file_id, tmp ? "tmp" : "dat");
}

static Size
axr_shmem_size(void)
{
	return add_size(add_size(MAXALIGN(sizeof(AxrShared)), hash_estimate_size(axr_max_entries, sizeof(AxrEntry))),
					hash_estimate_size(axr_max_entries, sizeof(AxrCoreEntry)));
}

static void
axr_shmem_request(void)
{
	if (prev_shmem_request_hook)
		prev_shmem_request_hook();
	RequestAddinShmemSpace(axr_shmem_size());
	RequestNamedLWLockTranche("axr", 1);
}

static void
axr_shmem_startup(void)
{
	bool		found;
	HASHCTL		info;

	if (prev_shmem_startup_hook)
		prev_shmem_startup_hook();
	LWLockAcquire(AddinShmemInitLock, LW_EXCLUSIVE);
	axr_shared = ShmemInitStruct("axr shared", sizeof(AxrShared), &found);
	if (!found)
	{
		memset(axr_shared, 0, sizeof(AxrShared));
		axr_shared->lock = &(GetNamedLWLockTranche("axr"))->lock;
		axr_shared->next_file_id = 1;
		ConditionVariableInit(&axr_shared->cv);
	}
	memset(&info, 0, sizeof(info));
	info.keysize = sizeof(AxrKey);
	info.entrysize = sizeof(AxrEntry);
	axr_hash = ShmemInitHash("axr hash", axr_max_entries, axr_max_entries, &info, HASH_ELEM | HASH_BLOBS);
	memset(&info, 0, sizeof(info));
	info.keysize = sizeof(AxrKey);
	info.entrysize = sizeof(AxrCoreEntry);
	axr_core_hash = ShmemInitHash("axr core hash", axr_max_entries, axr_max_entries, &info, HASH_ELEM | HASH_BLOBS);
	LWLockRelease(AddinShmemInitLock);

	if (!found)
	{
		/* fresh postmaster: remove stale files of a previous run */
		char		dir[MAXPGPATH];
		DIR		   *d;
		struct dirent *de;

		axr_dir(dir, sizeof(dir));
		(void) MakePGDirectory(dir);
		d = AllocateDir(dir);
		while ((de = ReadDir(d, dir)) != NULL)
		{
			char		p[MAXPGPATH];

			if (de->d_name[0] == '.')
				continue;
			snprintf(p, sizeof(p), "%s/%s", dir, de->d_name);
			(void) unlink(p);
		}
		FreeDir(d);
	}
}

static void
core_add_locked(const AxrKey *core, const AxrKey *variant)
{
	bool		found;
	AxrCoreEntry *c = hash_search(axr_core_hash, core, HASH_ENTER_NULL, &found);

	if (c == NULL)
		return;
	if (!found)
		c->n = 0;
	for (int i = 0; i < c->n; i++)
		if (c->variants[i].h1 == variant->h1 && c->variants[i].h2 == variant->h2)
			return;
	if (c->n < AXR_MAX_VARIANTS)
		c->variants[c->n++] = *variant;
	else
	{
		memmove(&c->variants[0], &c->variants[1], sizeof(AxrKey) * (AXR_MAX_VARIANTS - 1));
		c->variants[AXR_MAX_VARIANTS - 1] = *variant;	/* oldest variant becomes unreachable via the core */
	}
}

static void
core_remove_locked(const AxrKey *core, const AxrKey *variant)
{
	AxrCoreEntry *c = hash_search(axr_core_hash, core, HASH_FIND, NULL);

	if (c == NULL)
		return;
	for (int i = 0; i < c->n; i++)
		if (c->variants[i].h1 == variant->h1 && c->variants[i].h2 == variant->h2)
		{
			memmove(&c->variants[i], &c->variants[i + 1], sizeof(AxrKey) * (c->n - i - 1));
			c->n--;
			break;
		}
	if (c->n == 0)
		(void) hash_search(axr_core_hash, core, HASH_REMOVE, NULL);
}

static void
event_locked(char kind, AxrEntry *e, double wait_ms)
{
	char		p[MAXPGPATH];
	FILE	   *f;

	if (!axr_event_log)
		return;
	snprintf(p, sizeof(p), "%s/axr_events.csv", DataDir);
	f = AllocateFile(p, "a");
	if (f == NULL)
		return;
	if (kind == 'P' || kind == 'R')
		fprintf(f, "%c,%.6f,%016llx%016llx,%016llx%016llx,%s,%d,%d," INT64_FORMAT "," INT64_FORMAT ",%.3f,%.1f,%.0f,%d\n",
				kind, (double) GetCurrentTimestamp() / 1e6, (unsigned long long) e->key.h1,
				(unsigned long long) e->key.h2, (unsigned long long) e->sig.core.h1, (unsigned long long) e->sig.core.h2, e->task, e->node_tag,
				e->sig.ncols, e->nrows, e->nbytes, e->build_ms, e->est_cost, e->est_rows, e->est_width);
	else
		fprintf(f, "%c,%.6f,%016llx%016llx,,%s,%.1f\n", kind, (double) GetCurrentTimestamp() / 1e6,
				(unsigned long long) e->key.h1, (unsigned long long) e->key.h2, axr_task ? axr_task : "", wait_ms);
	FreeFile(f);
}

/* remove all entries and files (caller holds the lock exclusively) */
static void
axr_clear_locked(void)
{
	HASH_SEQ_STATUS st;
	AxrEntry   *e;

	hash_seq_init(&st, axr_hash);
	while ((e = hash_seq_search(&st)) != NULL)
	{
		if (e->state == AXR_READY)
		{
			char		p[MAXPGPATH];

			axr_file_path(e->file_id, p, sizeof(p), false);
			(void) unlink(p);
		}
		(void) hash_search(axr_hash, &e->key, HASH_REMOVE, NULL);
	}
	axr_shared->total_bytes = 0;
	axr_shared->n_ready = 0;
	axr_shared->n_ghost = 0;
	axr_shared->gdsf_L = 0;
	hash_seq_init(&st, axr_core_hash);
	{
		AxrCoreEntry *c;

		while ((c = hash_seq_search(&st)) != NULL)
			(void) hash_search(axr_core_hash, &c->key, HASH_REMOVE, NULL);
	}
}

/*
 * Writers. A transaction that writes is registered at the start of its first write (the cache is cleared and
 * AXR is off for every backend while it is open) and deregistered at commit/abort/prepare (cleared again; a
 * committed writer's xid enters a ring). Every entry that exists after a writer's end was therefore claimed after
 * that end; a build that spans a clear finds its entry gone at publish and is discarded. Reads and stores also
 * require a snapshot that sees every writer in the ring: a snapshot taken just before a writer became visible
 * would otherwise store or reuse data from before that write. The ring holds the last AXR_WRITER_RING ended
 * writers; missing an older one would need that many writers to end between a snapshot and its use.
 */
static bool axr_xact_writer = false;	/* this backend's transaction has written */
static TransactionId axr_writer_xid = InvalidTransactionId;
static bool axr_xact_global = false;	/* ... and is registered as a global writer */
static int	axr_xact_nrels = 0;	/* ... relations it is registered as a writer of (axr.invalidation = table) */
static Oid	axr_xact_rels[AXR_XACT_RELS];

/* add r to out[0..n) unless present; returns the new n, or -1 if it does not fit */
static int
add_relid(Oid *out, int n, int max, Oid r)
{
	for (int i = 0; i < n; i++)
		if (out[i] == r)
			return n;
	if (n >= max)
		return -1;
	out[n++] = r;
	return n;
}

static bool
has_relid(const Oid *rels, int n, Oid r)
{
	for (int i = 0; i < n; i++)
		if (rels[i] == r)
			return true;
	return false;
}

/* relations a planned statement reads (range-table relations and plan dependencies); -1 if more than max */
static int
stmt_relids(PlannedStmt *ps, Oid *out, int max)
{
	ListCell   *lc;
	int			n = 0;

	if (ps == NULL)
		return -1;
	foreach(lc, ps->rtable)
	{
		RangeTblEntry *rte = lfirst(lc);

		if (rte->rtekind == RTE_RELATION && OidIsValid(rte->relid) && (n = add_relid(out, n, max, rte->relid)) < 0)
			return -1;
	}
	foreach(lc, ps->relationOids)
		if ((n = add_relid(out, n, max, lfirst_oid(lc))) < 0)
			return -1;
	return n;
}

static void
ring_push_locked(TransactionId *ring, uint32 *next, int size, TransactionId x)
{
	if (TransactionIdIsValid(x))
		ring[(*next)++ % size] = x;
}

static AxrRelWriter *
rel_slot_find_locked(Oid relid)
{
	for (int i = 0; i < AXR_REL_SLOTS; i++)
		if (axr_shared->rels[i].relid == relid)
			return &axr_shared->rels[i];
	return NULL;
}

/*
 * Find or allocate the slot of a relation. An idle slot (no open writer) may be recycled: its ended writers move to
 * the global ring, which every statement checks, so no snapshot check is lost. NULL if every slot has open writers.
 */
static AxrRelWriter *
rel_slot_get_locked(Oid relid)
{
	AxrRelWriter *w = rel_slot_find_locked(relid),
			   *idle = NULL;

	if (w)
		return w;
	for (int i = 0; i < AXR_REL_SLOTS; i++)
	{
		AxrRelWriter *x = &axr_shared->rels[i];

		if (!OidIsValid(x->relid))
		{
			idle = x;
			break;
		}
		if (x->n_open == 0 && idle == NULL)
			idle = x;
	}
	if (idle == NULL)
		return NULL;
	for (int i = 0; i < AXR_REL_RING; i++)
		ring_push_locked(axr_shared->writer_xids, &axr_shared->writer_next, AXR_WRITER_RING, idle->ring[i]);
	memset(idle, 0, sizeof(*idle));
	idle->relid = relid;
	return idle;
}

/* remove one entry of any state (lock held) */
static void
remove_entry_locked(AxrEntry *e)
{
	if (e->state == AXR_READY)
	{
		char		p[MAXPGPATH];

		axr_file_path(e->file_id, p, sizeof(p), false);
		(void) unlink(p);		/* readers that already opened it keep reading */
		axr_shared->total_bytes -= e->nbytes;
		axr_shared->n_ready--;
	}
	else if (e->state == AXR_GHOST)
		axr_shared->n_ghost--;
	core_remove_locked(&e->sig.core, &e->key);
	(void) hash_search(axr_hash, &e->key, HASH_REMOVE, NULL);
}

/* remove every entry that depends on relid (lock held); a build in progress is then discarded at publish */
static void
axr_invalidate_rel_locked(Oid relid)
{
	HASH_SEQ_STATUS st;
	AxrEntry   *e;

	hash_seq_init(&st, axr_hash);
	while ((e = hash_seq_search(&st)) != NULL)
		if (e->nrels < 0 || has_relid(e->relids, e->nrels, relid))
		{
			remove_entry_locked(e);
			axr_shared->rel_removed++;
		}
}

static void
writer_begin_global(void)
{
	if (!axr_shared)
		return;
	LWLockAcquire(axr_shared->lock, LW_EXCLUSIVE);
	if (!axr_xact_global)
		axr_shared->n_writers++;
	axr_xact_global = true;
	axr_xact_writer = true;
	axr_clear_locked();
	axr_shared->writer_clears++;
	LWLockRelease(axr_shared->lock);
	ConditionVariableBroadcast(&axr_shared->cv);
}

/*
 * Register a writing statement that modifies the relations rels[0..n). Falls back to the global path for
 * axr.invalidation = global, unknown targets (n <= 0), partitioned or inherited targets (rows may be routed to
 * relations that are not listed) and when the fixed per-relation tables are full.
 */
static void
writer_begin_rels(const Oid *rels, int n)
{
	bool		fallback = false;

	if (!axr_shared)
		return;
	if (axr_invalidation == 0 || n <= 0)
	{
		writer_begin_global();
		return;
	}
	for (int i = 0; i < n; i++)
		if (get_rel_relkind(rels[i]) == RELKIND_PARTITIONED_TABLE || has_subclass(rels[i]) ||
			has_superclass(rels[i]))
		{
			LWLockAcquire(axr_shared->lock, LW_EXCLUSIVE);
			axr_shared->global_fallbacks++;
			LWLockRelease(axr_shared->lock);
			writer_begin_global();
			return;
		}
	LWLockAcquire(axr_shared->lock, LW_EXCLUSIVE);
	axr_xact_writer = true;
	for (int i = 0; i < n; i++)
	{
		AxrRelWriter *w;

		if (has_relid(axr_xact_rels, axr_xact_nrels, rels[i]))
			continue;			/* registered earlier in this transaction: its dependents are already gone */
		if (axr_xact_nrels >= AXR_XACT_RELS || (w = rel_slot_get_locked(rels[i])) == NULL)
		{
			fallback = true;
			break;
		}
		w->n_open++;
		axr_xact_rels[axr_xact_nrels++] = rels[i];
		axr_shared->rel_registrations++;
		axr_invalidate_rel_locked(rels[i]);
	}
	if (fallback)
		axr_shared->global_fallbacks++;
	LWLockRelease(axr_shared->lock);
	if (fallback)
		writer_begin_global();	/* relations registered above stay registered until the end */
	else
		ConditionVariableBroadcast(&axr_shared->cv);
}

static void
writer_end(TransactionId committed_xid)
{
	LWLockAcquire(axr_shared->lock, LW_EXCLUSIVE);
	if (axr_xact_global)
	{
		ring_push_locked(axr_shared->writer_xids, &axr_shared->writer_next, AXR_WRITER_RING, committed_xid);
		axr_shared->n_writers--;
		axr_clear_locked();
		axr_shared->writer_clears++;
	}
	for (int i = 0; i < axr_xact_nrels; i++)
	{
		AxrRelWriter *w = rel_slot_find_locked(axr_xact_rels[i]);	/* not recycled while n_open > 0 */

		Assert(w != NULL && w->n_open > 0);
		if (w == NULL)
			continue;
		ring_push_locked(w->ring, &w->next, AXR_REL_RING, committed_xid);
		w->n_open--;
		axr_invalidate_rel_locked(axr_xact_rels[i]);
	}
	LWLockRelease(axr_shared->lock);
	ConditionVariableBroadcast(&axr_shared->cv);
	axr_xact_writer = false;
	axr_xact_global = false;
	axr_xact_nrels = 0;
	axr_writer_xid = InvalidTransactionId;
}

static bool
ring_all_visible(const TransactionId *ring, int size, Snapshot snap)
{
	for (int i = 0; i < size; i++)
		if (TransactionIdIsValid(ring[i]) && XidInMVCCSnapshot(ring[i], snap))
			return false;
	return true;
}

/*
 * May this statement reuse or store results? Not in a writing transaction, only under READ COMMITTED, only if no
 * global writer is open and the snapshot sees the most recently ended global writers, and, for every relation the
 * statement reads (every relation if it reads too many to list), no writer of it is open and the snapshot sees its
 * most recently ended writers.
 */
static bool
axr_reads_allowed(Snapshot snap, PlannedStmt *ps)
{
	bool		ok;
	Oid			rels[64];
	int			n;

	if (axr_shared == NULL || axr_xact_writer || IsolationUsesXactSnapshot() || snap == NULL ||
		!IsMVCCSnapshot(snap))
		return false;
	n = stmt_relids(ps, rels, lengthof(rels));
	LWLockAcquire(axr_shared->lock, LW_SHARED);
	ok = axr_shared->n_writers == 0 && ring_all_visible(axr_shared->writer_xids, AXR_WRITER_RING, snap);
	for (int i = 0; ok && i < AXR_REL_SLOTS; i++)
	{
		AxrRelWriter *w = &axr_shared->rels[i];

		if (!OidIsValid(w->relid) || (n >= 0 && !has_relid(rels, n, w->relid)))
			continue;
		ok = w->n_open == 0 && ring_all_visible(w->ring, AXR_REL_RING, snap);
	}
	LWLockRelease(axr_shared->lock);
	return ok;
}

/* evict least-recently used READY entries until total_bytes + incoming <= budget (lock held) */
static void
axr_evict_locked(int64 incoming)
{
	int64		budget = (int64) axr_budget_mb * 1024 * 1024;

	while (axr_shared->total_bytes + incoming > budget && axr_shared->n_ready > 0)
	{
		HASH_SEQ_STATUS st;
		AxrEntry   *e,
				   *victim = NULL;
		char		p[MAXPGPATH];

		hash_seq_init(&st, axr_hash);
		while ((e = hash_seq_search(&st)) != NULL)
			if (e->state == AXR_READY &&
				(victim == NULL || (axr_evict == 1 ? e->prio < victim->prio : e->last_access < victim->last_access)))
				victim = e;
		if (victim == NULL)
			break;
		axr_file_path(victim->file_id, p, sizeof(p), false);
		(void) unlink(p);
		axr_shared->total_bytes -= victim->nbytes;
		axr_shared->n_ready--;
		axr_shared->evictions++;
		if (axr_evict == 1)
			axr_shared->gdsf_L = victim->prio;
		event_locked('E', victim, 0);
		core_remove_locked(&victim->sig.core, &victim->key);
		/* keep the metadata as a ghost (bounded: at most half the table), so later requests are observable */
		victim->state = AXR_GHOST;
		victim->file_id = 0;
		victim->last_access = GetCurrentTimestamp();
		axr_shared->n_ghost++;
		if (axr_shared->n_ghost > axr_max_entries / 2)
		{
			AxrEntry   *old = NULL;

			hash_seq_init(&st, axr_hash);
			while ((e = hash_seq_search(&st)) != NULL)
				if (e->state == AXR_GHOST && (old == NULL || e->last_access < old->last_access))
					old = e;
			if (old)
			{
				(void) hash_search(axr_hash, &old->key, HASH_REMOVE, NULL);
				axr_shared->n_ghost--;
			}
		}
	}
}

/* a plan asked for a result that was evicted (lock not held) */
static void
ghost_hit(const AxrKey *key)
{
	AxrEntry   *e;

	LWLockAcquire(axr_shared->lock, LW_EXCLUSIVE);
	e = hash_search(axr_hash, key, HASH_FIND, NULL);
	if (e && e->state == AXR_GHOST)
	{
		axr_shared->ghost_hits++;
		e->hits++;
		event_locked('G', e, 0);
	}
	LWLockRelease(axr_shared->lock);
}

/* GDSF priority: inflation value + (frequency x build time) per byte */
static double
gdsf_prio(AxrEntry *e)
{
	return axr_shared->gdsf_L + (double) (e->hits + 1) * e->build_ms / (double) Max(e->nbytes, 1);
}

static void
axr_xact_callback(XactEvent event, void *arg)
{
	ListCell   *lc;

	if (axr_xact_writer)
	{
		if (event == XACT_EVENT_PRE_COMMIT)
			axr_writer_xid = GetTopTransactionIdIfAny();
		else if (event == XACT_EVENT_COMMIT)
			writer_end(axr_writer_xid);
		else if (event == XACT_EVENT_ABORT)
			writer_end(axr_writer_xid);	/* valid if COMMIT PREPARED may have finished before the error */
		else if (event == XACT_EVENT_PREPARE)
			writer_end(InvalidTransactionId);	/* nothing became visible */
	}
	if (event != XACT_EVENT_ABORT && event != XACT_EVENT_PARALLEL_ABORT)
		return;
	if (axr_pending == NIL || !axr_shared)
		return;
	LWLockAcquire(axr_shared->lock, LW_EXCLUSIVE);
	foreach(lc, axr_pending)
	{
		AxrPendingBuild *pb = lfirst(lc);
		AxrEntry   *e = hash_search(axr_hash, &pb->key, HASH_FIND, NULL);

		if (e && e->state == AXR_BUILDING && e->builder_pid == MyProcPid)
		{
			core_remove_locked(&e->sig.core, &e->key);
			(void) hash_search(axr_hash, &pb->key, HASH_REMOVE, NULL);
			axr_shared->store_aborts++;
		}
		(void) unlink(pb->tmp_path);
	}
	LWLockRelease(axr_shared->lock);
	ConditionVariableBroadcast(&axr_shared->cv);
	list_free_deep(axr_pending);
	axr_pending = NIL;
}

/* ---------------- per-statement (backend-local) statistics ---------------- */
typedef struct AxrStmtStats
{
	int			planned_reuse;
	int			planned_superset;	/* reuses that project from a different/larger cached column set */
	int			planned_store;
	int64		bytes_written;
	int64		bytes_read;
	int64		rows_read;
	int			published;
	int			aborted;
	int			fallbacks;
	int			desc_checks;
	int			desc_mismatches;
	double		store_ms;		/* time spent in the children of stored subtrees */
	int			planned_inflight;	/* reuses planned against an entry still being built */
	int			waits;			/* waits for in-flight builds */
	int			wait_hits;
	double		wait_ms;
	/* diagnostics: outcome of every candidate subtree with estimated cost >= min_cost (count, sum of est. cost) */
	int			why_n[9];
	double		why_cost[9];
	int			unsup_n[AXR_NFAIL];	/* WHY_UNSUPPORTED broken down by AxrFail */
	double		unsup_cost[AXR_NFAIL];
}			AxrStmtStats;

typedef enum
{
	WHY_REUSE,
	WHY_STORE,
	WHY_UNSUPPORTED,			/* signature could not be resolved (params, sub-plans, unsupported nodes) */
	WHY_EXISTS,					/* entry exists but not usable (building by self / rejected) */
	WHY_LIMIT_PARENT,
	WHY_DENSITY,				/* cost policy: estimated density too low */
	WHY_COLMISS,				/* a READY result with the same core exists but lacks needed columns */
	WHY_UNVISITED,				/* inside a sub-plan, SubqueryScan or Append: never considered */
	WHY_MJ_INNER
}			AxrWhy;
static const char *const fail_names[] = {"param", "subplan", "initplan", "node", "expr", "cols", "other"};
static const char *const why_names[] = {"reuse", "store", "unsupported", "exists", "limit_parent", "density",
"colmiss", "unvisited", "mj_inner"};
static AxrStmtStats cur_stats;
static AxrStmtStats last_stats;

/* ---------------- CustomScan: shared definitions ---------------- */
static CustomScanMethods axr_reuse_plan_methods;
static CustomScanMethods axr_store_plan_methods;
static CustomExecMethods axr_reuse_exec_methods;
static CustomExecMethods axr_store_exec_methods;

typedef struct AxrScanState
{
	CustomScanState css;
	AxrKey		key;
	AxrSig		sig;			/* store: own layout; reuse: cached layout */
	double		est_cost;
	double		est_rows;
	int			est_width;
	int			node_tag;
	bool		is_store;
	/* reuse */
	FILE	   *in;
	bool		fallback;		/* reuse planned, file missing: run original subtree */
	/* store */
	FILE	   *out;
	char		tmp_path[MAXPGPATH];
	uint64		file_id;
	int64		nrows;
	int64		nbytes;
	bool		done;			/* child exhausted */
	bool		building;		/* we own a BUILDING entry */
	instr_time	child_time;		/* time spent inside the child while building (work a later hit avoids) */
	bool		started;
	bool		reading;		/* store whose key another backend built meanwhile: serve its file instead */
	bool		explain_only;
	AxrDesc		desc;			/* this node's own description (store: written to the file; reuse: compared) */
	int			map[AXR_MAX_COLS];	/* own column i -> column of the file's layout */
	long		data_off;		/* where the rows start in the open file (after the description) */
}			AxrScanState;

/*
 * custom_private = [key.h1, key.h2, core.h1, core.h2, ncols, "hash:type:typmod:coll" x ncols, estimates,
 *					 own core description, own ncols, own column description x own ncols, nested descriptions]
 */
static List *
sig_to_private(const AxrKey *key, const AxrSig *sig, Plan *child)
{
	List	   *l = list_make5(makeString(psprintf("%llu", (unsigned long long) key->h1)),
							   makeString(psprintf("%llu", (unsigned long long) key->h2)),
							   makeString(psprintf("%llu", (unsigned long long) sig->core.h1)),
							   makeString(psprintf("%llu", (unsigned long long) sig->core.h2)),
							   makeString(psprintf("%d", sig->ncols)));

	for (int i = 0; i < sig->ncols; i++)
		l = lappend(l, makeString(psprintf("%llu:%u:%d:%u", (unsigned long long) sig->col_hash[i], sig->col_type[i],
										   sig->col_typmod[i], sig->col_coll[i])));
	l = lappend(l, makeString(psprintf("%.17g:%.17g:%d:%d", child->total_cost, child->plan_rows, child->plan_width,
									   (int) nodeTag(child))));
	return l;
}

static void
sig_from_private(List *priv, AxrKey *key, AxrSig *sig, double *est_cost, double *est_rows, int *est_width,
				 int *node_tag)
{
	key->h1 = strtoull(strVal(list_nth(priv, 0)), NULL, 10);
	key->h2 = strtoull(strVal(list_nth(priv, 1)), NULL, 10);
	sig->core.h1 = strtoull(strVal(list_nth(priv, 2)), NULL, 10);
	sig->core.h2 = strtoull(strVal(list_nth(priv, 3)), NULL, 10);
	sig->ncols = atoi(strVal(list_nth(priv, 4)));
	for (int i = 0; i < sig->ncols; i++)
	{
		unsigned long long h;
		unsigned int t,
					c;
		int			m;

		if (sscanf(strVal(list_nth(priv, 5 + i)), "%llu:%u:%d:%u", &h, &t, &m, &c) != 4)
			elog(ERROR, "axr: malformed private column descriptor");
		sig->col_hash[i] = h;
		sig->col_type[i] = t;
		sig->col_typmod[i] = m;
		sig->col_coll[i] = c;
	}
	if (sscanf(strVal(list_nth(priv, 5 + sig->ncols)), "%lg:%lg:%d:%d", est_cost, est_rows, est_width, node_tag) != 4)
		elog(ERROR, "axr: malformed private estimates");
}

/*
 * Wrap `child` in a CustomScan producing exactly the child's output columns.
 * Store: the scan tuple layout is the child's own output.
 * Reuse: the scan tuple layout is the CACHED entry's layout (`cached`), and `map[i]` gives, for the child's i-th
 * output column, the position in the cached layout; the plan target list projects from the cached layout (by
 * INDEX_VAR), so the executor's standard projection produces the child's columns.
 */
static CustomScan *
make_axr_scan(Plan *child, const AxrKey *key, const AxrSig *own, const AxrSig *cached, const int *map,
			  bool is_store, int node_id, const AxrDesc *desc)
{
	CustomScan *cs = makeNode(CustomScan);
	const AxrSig *layout = is_store ? own : cached;
	List	   *scan_tlist = NIL,
			   *tlist = NIL;
	ListCell   *lc;
	int			i = 0;

	for (int j = 0; j < layout->ncols; j++)
		scan_tlist = lappend(scan_tlist,
							 makeTargetEntry((Expr *) makeNullConst(layout->col_type[j], layout->col_typmod[j],
																	layout->col_coll[j]),
											 j + 1, NULL, false));
	foreach(lc, child->targetlist)
	{
		TargetEntry *te = lfirst(lc);
		int			pos = is_store ? i : map[i];

		tlist = lappend(tlist, makeTargetEntry((Expr *) makeVar(INDEX_VAR, pos + 1, layout->col_type[pos],
																layout->col_typmod[pos], layout->col_coll[pos], 0),
											   i + 1, te->resname ? pstrdup(te->resname) : NULL, te->resjunk));
		i++;
	}
	cs->scan.plan.startup_cost = is_store ? child->startup_cost : 0;
	cs->scan.plan.total_cost = is_store ? child->total_cost : child->plan_rows * cpu_tuple_cost;
	cs->scan.plan.plan_rows = child->plan_rows;
	cs->scan.plan.plan_width = child->plan_width;
	cs->scan.plan.parallel_aware = false;
	cs->scan.plan.parallel_safe = false;
	cs->scan.plan.plan_node_id = node_id;	/* unique: parallel/EXPLAIN machinery keys on it */
	cs->scan.plan.targetlist = tlist;
	cs->scan.plan.qual = NIL;
	cs->scan.plan.extParam = bms_copy(child->extParam);
	cs->scan.plan.allParam = bms_copy(child->allParam);
	cs->scan.scanrelid = 0;
	cs->flags = 0;
	cs->custom_plans = list_make1(child);	/* store: the producer; reuse: fallback */
	cs->custom_scan_tlist = scan_tlist;
	cs->custom_private = sig_to_private(key, layout, child);
	cs->custom_private = lappend(cs->custom_private, makeString(pstrdup(desc->core)));
	cs->custom_private = lappend(cs->custom_private, makeString(psprintf("%d", desc->ncols)));
	for (int j = 0; j < desc->ncols; j++)
		cs->custom_private = lappend(cs->custom_private, makeString(pstrdup(desc->col[j])));
	cs->custom_private = lappend(cs->custom_private, makeString(pstrdup(desc->nested)));
	cs->methods = is_store ? &axr_store_plan_methods : &axr_reuse_plan_methods;
	return cs;
}

/* ---------------- planning ---------------- */
static void
why(AxrWhy w, Plan *plan)
{
	cur_stats.why_n[w]++;
	cur_stats.why_cost[w] += plan->total_cost;
}
typedef struct AxrPlanCtx
{
	const AxrStmtCtx *sc;
	int			n_reuse;
	int			n_store;
	int			next_node_id;
}			AxrPlanCtx;

static int
max_plan_node_id(Plan *plan)
{
	int			m;
	ListCell   *lc;
	List	   *extra = NIL;

	if (plan == NULL)
		return -1;
	m = plan->plan_node_id;
	m = Max(m, max_plan_node_id(plan->lefttree));
	m = Max(m, max_plan_node_id(plan->righttree));
	switch (nodeTag(plan))
	{
		case T_Append:
			extra = ((Append *) plan)->appendplans;
			break;
		case T_MergeAppend:
			extra = ((MergeAppend *) plan)->mergeplans;
			break;
		case T_BitmapAnd:
			extra = ((BitmapAnd *) plan)->bitmapplans;
			break;
		case T_BitmapOr:
			extra = ((BitmapOr *) plan)->bitmapplans;
			break;
		case T_CustomScan:
			extra = ((CustomScan *) plan)->custom_plans;
			break;
		case T_SubqueryScan:
			m = Max(m, max_plan_node_id(((SubqueryScan *) plan)->subplan));
			break;
		default:
			break;
	}
	foreach(lc, extra)
		m = Max(m, max_plan_node_id(lfirst(lc)));
	return m;
}

static bool
is_candidate_type(Plan *plan, bool is_root)
{
	switch (nodeTag(plan))
	{
		case T_Agg:
		case T_HashJoin:
		case T_MergeJoin:
		case T_NestLoop:
		case T_Sort:
		case T_Unique:
		case T_SubqueryScan:
		case T_Append:
		case T_MergeAppend:
		case T_WindowAgg:
		case T_Group:
			return true;
		case T_Limit:
		case T_SeqScan:
		case T_IndexScan:
		case T_IndexOnlyScan:
		case T_BitmapHeapScan:
		case T_Gather:
		case T_GatherMerge:
			return true;		/* whole Gather subtrees only; never below */
		default:
			return false;
	}
}

/* state of an exact variant: AXR_READY / AXR_BUILDING, or -1 if absent */
static int
lookup_state(const AxrKey *key)
{
	AxrEntry   *e;
	int			st = -1;

	LWLockAcquire(axr_shared->lock, LW_SHARED);
	e = hash_search(axr_hash, key, HASH_FIND, NULL);
	if (e)
		st = (int) e->state;
	LWLockRelease(axr_shared->lock);
	return st;
}

/*
 * Find a variant with the same resolved core whose columns contain every column `need` asks for: a READY one, or
 * else (axr.inflight) one that another backend is still building. On success fills *key_out, *cached_out,
 * *inflight and map[i] = position of need's i-th column in the cached layout.
 */
static bool
find_reusable(const AxrSig *need, AxrKey *key_out, AxrSig *cached_out, int *map, bool *inflight)
{
	AxrCoreEntry *c;
	bool		ok = false;
	AxrKey		exact;

	axr_variant_key(need, &exact);
	LWLockAcquire(axr_shared->lock, LW_SHARED);
	c = hash_search(axr_core_hash, &need->core, HASH_FIND, NULL);
	for (int pass = 0; pass < (axr_inflight ? 2 : 1) && !ok; pass++)
	{
		for (int v = 0; c && v < c->n && !ok; v++)
		{
			AxrEntry   *e = hash_search(axr_hash, &c->variants[v], HASH_FIND, NULL);
			bool		all = true;

			if (e == NULL || (!axr_superset && (e->key.h1 != exact.h1 || e->key.h2 != exact.h2)))
				continue;
			if (pass == 0 ? e->state != AXR_READY
				: (e->state != AXR_BUILDING || e->builder_pid == MyProcPid))
				continue;
			for (int i = 0; i < need->ncols && all; i++)
			{
				int			j;

				for (j = 0; j < e->sig.ncols; j++)
					if (e->sig.col_hash[j] == need->col_hash[i] && e->sig.col_type[j] == need->col_type[i] &&
						e->sig.col_typmod[j] == need->col_typmod[i] && e->sig.col_coll[j] == need->col_coll[i])
						break;
				if (j == e->sig.ncols)
					all = false;
				else
					map[i] = j;
			}
			if (all)
			{
				*key_out = e->key;
				*cached_out = e->sig;
				*inflight = (pass == 1);
				ok = true;
			}
		}
	}
	LWLockRelease(axr_shared->lock);
	return ok;
}

/* does any READY variant of this core exist? (diagnostics: a column miss) */
static bool
core_has_ready(const AxrKey *core)
{
	AxrCoreEntry *c;
	bool		r = false;

	LWLockAcquire(axr_shared->lock, LW_SHARED);
	c = hash_search(axr_core_hash, core, HASH_FIND, NULL);
	for (int v = 0; c && v < c->n && !r; v++)
	{
		AxrEntry   *e = hash_search(axr_hash, &c->variants[v], HASH_FIND, NULL);

		r = (e && e->state == AXR_READY);
	}
	LWLockRelease(axr_shared->lock);
	return r;
}

/* diagnostics: candidate subtrees (cost >= min_cost) that rewrite_plan never visits */
static void
count_unvisited(Plan *plan)
{
	ListCell   *lc;
	List	   *kids = NIL;

	if (plan == NULL)
		return;
	if (is_candidate_type(plan, false) && plan->total_cost >= axr_min_cost)
		why(WHY_UNVISITED, plan);
	count_unvisited(plan->lefttree);
	count_unvisited(plan->righttree);
	if (IsA(plan, SubqueryScan))
		count_unvisited(((SubqueryScan *) plan)->subplan);
	else if (IsA(plan, Append))
		kids = ((Append *) plan)->appendplans;
	else if (IsA(plan, MergeAppend))
		kids = ((MergeAppend *) plan)->mergeplans;
	foreach(lc, kids)
		count_unvisited(lfirst(lc));
}

static void rewrite_children(Plan *plan, AxrPlanCtx *ctx);

/*
 * Rewrite a (sub)plan top-down. Not replaceable: the inner child of a MergeJoin (mark/restore). Not storable:
 * the direct child of a Limit (it would block the top-N bound pass-down and is rarely consumed completely).
 * The Hash node itself is never a candidate (HashJoin needs a HashState); nothing below a Gather is touched.
 */
static Plan *
rewrite_plan(Plan *plan, AxrPlanCtx *ctx, NodeTag parent_tag, bool is_inner, bool is_root)
{
	AxrSig		sig;
	AxrDesc		desc;
	AxrFail		fail_why = AXR_FAIL_OTHER;
	bool		gather = (plan != NULL && (nodeTag(plan) == T_Gather || nodeTag(plan) == T_GatherMerge));

	if (plan == NULL)
		return NULL;
	if (is_candidate_type(plan, is_root) && plan->total_cost >= axr_min_cost &&
		(axr_mode == AXR_MODE_SUBPLAN || is_root))
	{
		if (parent_tag == T_MergeJoin && is_inner)
			why(WHY_MJ_INNER, plan);
	}

	/*
	 * Subtrees cheaper than min_cost are never stored, and the same subtree has the same estimated cost in every
	 * query, so they can never be reused either: skip signing them (planning overhead on small statements).
	 */
	if ((is_candidate_type(plan, is_root) || gather) && !(parent_tag == T_MergeJoin && is_inner) &&
		(axr_mode == AXR_MODE_SUBPLAN || is_root) && plan->total_cost >= axr_min_cost &&
		axr_resolve_subtree(plan, ctx->sc, &sig, &desc, &fail_why))
	{
		AxrKey		rkey,
					vkey;
		AxrSig		cached;
		int			map[AXR_MAX_COLS];
		bool		inflight;
		bool		colmiss;
		int			vstate;

		axr_variant_key(&sig, &vkey);
		if (find_reusable(&sig, &rkey, &cached, map, &inflight))
		{
			why(WHY_REUSE, plan);
			ctx->n_reuse++;
			cur_stats.planned_reuse++;
			if (inflight)
				cur_stats.planned_inflight++;
			if (rkey.h1 != vkey.h1 || rkey.h2 != vkey.h2)
			{
				cur_stats.planned_superset++;
				LWLockAcquire(axr_shared->lock, LW_EXCLUSIVE);
				axr_shared->superset_hits++;	/* counted when planned (the Reuse node only knows the cached layout) */
				LWLockRelease(axr_shared->lock);
			}
			return (Plan *) make_axr_scan(plan, &rkey, &sig, &cached, map, false, ctx->next_node_id++, &desc);
		}
		colmiss = core_has_ready(&sig.core);
		if (colmiss)
			why(WHY_COLMISS, plan);	/* in addition to what happens next (normally: store this variant) */
		vstate = lookup_state(&vkey);
		if (vstate == AXR_GHOST)
			ghost_hit(&vkey);
		if ((vstate < 0 || vstate == AXR_GHOST) && parent_tag != T_Limit &&
			(axr_max_entry_mb <= 0 ||
			 plan->plan_rows * (plan->plan_width + 24) <= 4.0 * axr_max_entry_mb * 1024 * 1024) &&
			(axr_policy != AXR_POLICY_COST ||
			 plan->total_cost >= axr_min_density * Max(1.0, plan->plan_rows * (plan->plan_width + 24))))
		{
			/* admit: rewrite descendants first (they may be reused/stored too), then wrap */
			if (!gather && axr_mode == AXR_MODE_SUBPLAN)
				rewrite_children(plan, ctx);
			why(WHY_STORE, plan);
			ctx->n_store++;
			cur_stats.planned_store++;
			return (Plan *) make_axr_scan(plan, &vkey, &sig, NULL, NULL, true, ctx->next_node_id++, &desc);
		}
		if (vstate >= 0 && vstate != AXR_GHOST)
			why(WHY_EXISTS, plan);
		else if (parent_tag == T_Limit)
			why(WHY_LIMIT_PARENT, plan);
		else
			why(WHY_DENSITY, plan);
	}
	else if ((is_candidate_type(plan, is_root) || gather) && !(parent_tag == T_MergeJoin && is_inner) &&
			 (axr_mode == AXR_MODE_SUBPLAN || is_root) && plan->total_cost >= axr_min_cost)
	{
		why(WHY_UNSUPPORTED, plan);
		cur_stats.unsup_n[fail_why]++;
		cur_stats.unsup_cost[fail_why] += plan->total_cost;
	}
	/* never descend below a Gather: those nodes run in parallel workers */
	if (axr_mode == AXR_MODE_SUBPLAN && !gather)
		rewrite_children(plan, ctx);
	return plan;
}

static void
rewrite_children(Plan *plan, AxrPlanCtx *ctx)
{
	ListCell   *lc;

	plan->lefttree = rewrite_plan(plan->lefttree, ctx, nodeTag(plan), false, false);
	plan->righttree = rewrite_plan(plan->righttree, ctx, nodeTag(plan), true, false);
	if (!ctx->sc->full)
		return;					/* basic coverage (v2) never looked inside sub-query scans or appends */
	if (IsA(plan, SubqueryScan))
		((SubqueryScan *) plan)->subplan = rewrite_plan(((SubqueryScan *) plan)->subplan, ctx, T_SubqueryScan,
														false, false);
	else if (IsA(plan, Append))
		foreach(lc, ((Append *) plan)->appendplans)
			lfirst(lc) = rewrite_plan(lfirst(lc), ctx, T_Append, false, false);
	else if (IsA(plan, MergeAppend))
		foreach(lc, ((MergeAppend *) plan)->mergeplans)
			lfirst(lc) = rewrite_plan(lfirst(lc), ctx, T_MergeAppend, false, false);
}

/* every initPlan SubPlan (uncorrelated sub-query or CTE) in a plan tree */
static void
collect_initplans(Plan *plan, AxrStmtCtx *sc)
{
	ListCell   *lc;
	List	   *kids = NIL;

	if (plan == NULL)
		return;
	foreach(lc, plan->initPlan)
	{
		SubPlan    *sp = lfirst(lc);
		ListCell   *lp;

		sc->initplans = lappend(sc->initplans, sp);
		foreach(lp, sp->setParam)
			sc->init_params = bms_add_member(sc->init_params, lfirst_int(lp));
	}
	collect_initplans(plan->lefttree, sc);
	collect_initplans(plan->righttree, sc);
	if (IsA(plan, SubqueryScan))
		collect_initplans(((SubqueryScan *) plan)->subplan, sc);
	else if (IsA(plan, Append))
		kids = ((Append *) plan)->appendplans;
	else if (IsA(plan, MergeAppend))
		kids = ((MergeAppend *) plan)->mergeplans;
	else if (IsA(plan, BitmapAnd))
		kids = ((BitmapAnd *) plan)->bitmapplans;
	else if (IsA(plan, BitmapOr))
		kids = ((BitmapOr *) plan)->bitmapplans;
	foreach(lc, kids)
		collect_initplans(lfirst(lc), sc);
}

static PlannedStmt *
axr_planner(Query *parse, const char *query_string, int cursorOptions, ParamListInfo boundParams)
{
	PlannedStmt *stmt;

	last_stats = cur_stats;		/* stats of the previous statement of this backend */
	memset(&cur_stats, 0, sizeof(cur_stats));
	stmt = prev_planner_hook ? prev_planner_hook(parse, query_string, cursorOptions, boundParams)
		: standard_planner(parse, query_string, cursorOptions, boundParams);

	if (axr_mode == AXR_MODE_OFF || axr_shared == NULL)
		return stmt;
	/* writes are registered when they execute (axr_ExecutorStart), which also covers cached plans */
	if (parse->commandType != CMD_SELECT || parse->rowMarks != NIL || parse->hasModifyingCTE)
		return stmt;
	if (!axr_reads_allowed(ActiveSnapshotSet() ? GetActiveSnapshot() : NULL, stmt))
		return stmt;
	/*
	 * Only immutable expressions: a stable function (now(), current_date, settings-dependent conversions) may
	 * return another value in a later statement, so its results must not be reused.
	 */
	if (contain_mutable_functions((Node *) parse) || (cursorOptions & CURSOR_OPT_SCROLL))
		return stmt;
	{
		AxrStmtCtx	sc = {stmt->rtable, stmt->subplans, NIL, NULL, axr_coverage == 1};
		AxrPlanCtx	ctx = {&sc, 0, 0, 0};
		ListCell   *lc;
		Bitmapset  *init_ids = NULL;
		int			i = 0;

		ctx.next_node_id = max_plan_node_id(stmt->planTree) + 1;
		collect_initplans(stmt->planTree, &sc);
		foreach(lc, stmt->subplans)
		{
			ctx.next_node_id = Max(ctx.next_node_id, max_plan_node_id(lfirst(lc)) + 1);
			collect_initplans(lfirst(lc), &sc);
		}
		foreach(lc, sc.initplans)
			init_ids = bms_add_member(init_ids, ((SubPlan *) lfirst(lc))->plan_id);

		stmt->planTree = rewrite_plan(stmt->planTree, &ctx, T_Invalid, false, true);
		/*
		 * Uncorrelated sub-plans (InitPlans, CTEs) run once, in the leader: rewrite them too. Correlated SubPlans
		 * are re-executed per outer row (and may run in parallel workers): never rewritten.
		 */
		foreach(lc, stmt->subplans)
		{
			i++;
			if (lfirst(lc) == NULL)
				continue;
			if (bms_is_member(i, init_ids) && sc.full)
				lfirst(lc) = rewrite_plan(lfirst(lc), &ctx, T_Invalid, false, false);
			else
				count_unvisited(lfirst(lc));
		}
		if (axr_verbose && (ctx.n_reuse || ctx.n_store))
			elog(LOG, "axr plan: reuse=%d store=%d task=%s", ctx.n_reuse, ctx.n_store, axr_task ? axr_task : "");
	}
	return stmt;
}

static void
axr_ProcessUtility(PlannedStmt *pstmt, const char *queryString, bool readOnlyTree, ProcessUtilityContext context,
				   ParamListInfo params, QueryEnvironment *queryEnv, DestReceiver *dest, QueryCompletion *qc)
{
	Node	   *n = pstmt->utilityStmt;

	/* conservative: anything that is not a pure read/session utility is a write (EXECUTE: see ExecutorStart) */
	if (axr_shared && !(IsA(n, VariableSetStmt) || IsA(n, VariableShowStmt) || IsA(n, ExplainStmt) ||
						(IsA(n, TransactionStmt) && ((TransactionStmt *) n)->kind != TRANS_STMT_COMMIT_PREPARED &&
						 ((TransactionStmt *) n)->kind != TRANS_STMT_ROLLBACK_PREPARED) ||
						IsA(n, DeallocateStmt) || IsA(n, PrepareStmt) ||
						IsA(n, ExecuteStmt) || IsA(n, DiscardStmt) || IsA(n, CheckPointStmt)))
	{
		writer_begin_global();

		/*
		 * COMMIT PREPARED makes the writes of another transaction visible, whose xid this backend does not know. Give
		 * this transaction an xid of its own to enter into the ring: it is assigned before the prepared transaction
		 * ends and ends after it, so every snapshot that misses the prepared transaction also misses this xid.
		 */
		if (IsA(n, TransactionStmt) && ((TransactionStmt *) n)->kind == TRANS_STMT_COMMIT_PREPARED &&
			!RecoveryInProgress())
			axr_writer_xid = GetTopTransactionId();
	}
	if (prev_ProcessUtility)
		prev_ProcessUtility(pstmt, queryString, readOnlyTree, context, params, queryEnv, dest, qc);
	else
		standard_ProcessUtility(pstmt, queryString, readOnlyTree, context, params, queryEnv, dest, qc);
}

/* every execution of a writing statement (also from cached plans, SPI and EXECUTE) registers a writer */
static void
axr_ExecutorStart(QueryDesc *queryDesc, int eflags)
{
	if (axr_shared && !(eflags & EXEC_FLAG_EXPLAIN_ONLY) && !IsParallelWorker() &&
		(queryDesc->operation != CMD_SELECT || queryDesc->plannedstmt->hasModifyingCTE))
	{
		PlannedStmt *ps = queryDesc->plannedstmt;
		Oid			rels[AXR_XACT_RELS];
		int			n = 0;
		ListCell   *lc;

		/* result relations of all ModifyTable nodes (incl. data-modifying CTEs); writes done by triggers and
		 * foreign-key actions run through SPI and reach this hook themselves */
		foreach(lc, ps->resultRelations)
		{
			RangeTblEntry *rte = rt_fetch(lfirst_int(lc), ps->rtable);

			if (rte->rtekind != RTE_RELATION || (n = add_relid(rels, n, AXR_XACT_RELS, rte->relid)) < 0)
			{
				n = -1;
				break;
			}
		}
		writer_begin_rels(rels, n);
	}
	if (prev_ExecutorStart)
		prev_ExecutorStart(queryDesc, eflags);
	else
		standard_ExecutorStart(queryDesc, eflags);
}

/* ---------------- execution ---------------- */
static Node *
axr_create_state(CustomScan *cs, bool is_store)
{
	AxrScanState *st = palloc0(sizeof(AxrScanState));

	NodeSetTag(st, T_CustomScanState);
	st->css.methods = is_store ? &axr_store_exec_methods : &axr_reuse_exec_methods;
	st->css.slotOps = &TTSOpsMinimalTuple;
	st->is_store = is_store;
	sig_from_private(cs->custom_private, &st->key, &st->sig, &st->est_cost, &st->est_rows, &st->est_width,
					 &st->node_tag);
	{
		int			b = 6 + st->sig.ncols;	/* first element after the estimates */
		int			i = 0;
		ListCell   *lc;

		st->desc.core = strVal(list_nth(cs->custom_private, b));
		st->desc.ncols = atoi(strVal(list_nth(cs->custom_private, b + 1)));
		for (int j = 0; j < st->desc.ncols; j++)
			st->desc.col[j] = strVal(list_nth(cs->custom_private, b + 2 + j));
		st->desc.nested = strVal(list_nth(cs->custom_private, b + 2 + st->desc.ncols));
		/* store: own layout; reuse: the target list projects own column i from the file's column map[i] */
		foreach(lc, cs->scan.plan.targetlist)
		{
			TargetEntry *te = lfirst(lc);

			if (i >= st->desc.ncols || !IsA(te->expr, Var))
				elog(ERROR, "axr: unexpected target list of an AXR node");
			st->map[i++] = ((Var *) te->expr)->varattno - 1;
		}
		if (i != st->desc.ncols)
			elog(ERROR, "axr: description does not match the target list");
	}
	return (Node *) st;
}

static Node *
axr_create_reuse_state(CustomScan *cs)
{
	return axr_create_state(cs, false);
}

static Node *
axr_create_store_state(CustomScan *cs)
{
	return axr_create_state(cs, true);
}

/* count a hit on a READY entry and return its file id (lock held exclusively) */
static uint64
hit_locked(AxrEntry *e, double wait_ms)
{
	e->hits++;
	e->hit_ms_saved += e->build_ms;
	e->prio = gdsf_prio(e);
	event_locked('H', e, wait_ms);
	e->last_access = GetCurrentTimestamp();
	axr_shared->hits++;
	axr_shared->saved_build_ms += e->build_ms;
	return e->file_id;
}

/*
 * A backend waits for another backend's build only while it owns no build itself. A waiter therefore never has
 * waiters of its own, so waits-for chains have length one and cannot form a cycle.
 */
static bool
can_wait(void)
{
	return axr_inflight && axr_pending == NIL;
}

typedef enum
{
	WAIT_READY,
	WAIT_GONE,
	WAIT_TIMEOUT
}			WaitResult;

/* wait until another backend's BUILDING entry `key` is READY (counts the hit, sets *fid) or disappears */
static WaitResult
wait_for_build(const AxrKey *key, uint64 *fid)
{
	instr_time	t0,
				t1;
	double		ms = 0;
	int			r = -1;

	INSTR_TIME_SET_CURRENT(t0);
	ConditionVariablePrepareToSleep(&axr_shared->cv);
	for (;;)
	{
		AxrEntry   *e;

		INSTR_TIME_SET_CURRENT(t1);
		INSTR_TIME_SUBTRACT(t1, t0);
		ms = INSTR_TIME_GET_MILLISEC(t1);
		LWLockAcquire(axr_shared->lock, LW_EXCLUSIVE);
		e = hash_search(axr_hash, key, HASH_FIND, NULL);
		if (e && e->state == AXR_READY)
		{
			*fid = hit_locked(e, ms);
			axr_shared->wait_hits++;
			r = WAIT_READY;
		}
		else if (e == NULL || e->state != AXR_BUILDING || e->builder_pid == MyProcPid)
			r = WAIT_GONE;
		else if (axr_wait_timeout_ms > 0 && ms >= axr_wait_timeout_ms)
			r = WAIT_TIMEOUT;
		if (r >= 0)
		{
			axr_shared->waits++;
			axr_shared->wait_ms += ms;
		}
		LWLockRelease(axr_shared->lock);
		if (r >= 0)
			break;
		/* woken by a publish/abort broadcast; the timeout only bounds a missed or unrelated wakeup */
		(void) ConditionVariableTimedSleep(&axr_shared->cv, 1000, PG_WAIT_EXTENSION);
	}
	ConditionVariableCancelSleep();
	cur_stats.waits++;
	cur_stats.wait_ms += ms;
	if (r == WAIT_READY)
		cur_stats.wait_hits++;
	return (WaitResult) r;
}

/*
 * Every result file starts with the description of the result (AxrDesc): magic, core, columns, nested sub-plans.
 * A reader compares it with its own description before reading any row, so a hash collision cannot return a
 * wrong result: on any difference the reader recomputes. The description is not counted in nbytes.
 */
#define AXR_DESC_MAGIC 0x31445841	/* "AXD1" */

static void
desc_put(FILE *f, const char *s, uint32 len)
{
	if (fwrite(&len, sizeof(len), 1, f) != 1 || (len > 0 && fwrite(s, len, 1, f) != 1))
		ereport(ERROR, (errcode_for_file_access(), errmsg("axr: write failed: %m")));
}

static void
desc_write(FILE *f, const AxrDesc *d)
{
	uint32		magic = AXR_DESC_MAGIC,
				n = d->ncols;

	if (fwrite(&magic, sizeof(magic), 1, f) != 1)
		ereport(ERROR, (errcode_for_file_access(), errmsg("axr: write failed: %m")));
	desc_put(f, d->core, strlen(d->core));
	if (fwrite(&n, sizeof(n), 1, f) != 1)
		ereport(ERROR, (errcode_for_file_access(), errmsg("axr: write failed: %m")));
	for (int i = 0; i < d->ncols; i++)
		desc_put(f, d->col[i], strlen(d->col[i]));
	desc_put(f, d->nested, strlen(d->nested));
}

/* read one length-prefixed text (palloc'd, NUL-terminated); NULL on a short or implausible read */
static char *
desc_get(FILE *f, uint32 *len)
{
	char	   *s;

	if (fread(len, sizeof(*len), 1, f) != 1 || *len > MaxAllocSize - 1)
		return NULL;
	s = palloc(*len + 1);
	if (*len > 0 && fread(s, *len, 1, f) != 1)
	{
		pfree(s);
		return NULL;
	}
	s[*len] = '\0';
	return s;
}

/* next "<hex>:<len>:<text>" entry of a nested-descriptions string; false at the end or if malformed */
static bool
nested_next(const char **p, const char *end, const char **hex, const char **text, long *len)
{
	char	   *q;

	if (*p >= end)
		return false;
	if (end - *p < 34 || (*p)[32] != ':')
		return false;
	*hex = *p;
	*len = strtol(*p + 33, &q, 10);
	if (q >= end || *q != ':' || *len < 0 || *len > end - (q + 1))
		return false;
	*text = q + 1;
	*p = *text + *len;
	return true;
}

/* every nested description of `own` must occur, with the same text, in `stored` */
static bool
nested_contained(const char *own, const char *stored)
{
	const char *p = own,
			   *pe = own + strlen(own),
			   *se = stored + strlen(stored);
	const char *h,
			   *t;
	long		n;

	while (p < pe)
	{
		const char *q = stored,
				   *h2,
				   *t2;
		long		n2;
		bool		found = false;

		if (!nested_next(&p, pe, &h, &t, &n))
			return false;
		while (!found && nested_next(&q, se, &h2, &t2, &n2))
			found = (memcmp(h, h2, 32) == 0 && n == n2 && memcmp(t, t2, n) == 0);
		if (!found)
			return false;
	}
	return true;
}

/*
 * Read the description at the start of st->in and compare it with the node's own: same core, own column i equal to
 * the file's column map[i], every nested sub-plan the same. On success the file is positioned at the first row.
 */
static bool
desc_check(AxrScanState *st)
{
	uint32		magic,
				len,
				n = 0;
	char	   *core = NULL,
			   *nested = NULL;
	char	   *cols[AXR_MAX_COLS];
	int			got = 0;
	bool		ok;
	instr_time	t0,
				t1;

	INSTR_TIME_SET_CURRENT(t0);
	ok = fread(&magic, sizeof(magic), 1, st->in) == 1 && magic == AXR_DESC_MAGIC &&
		(core = desc_get(st->in, &len)) != NULL && fread(&n, sizeof(n), 1, st->in) == 1 && n <= AXR_MAX_COLS;
	for (; ok && got < (int) n; got++)
		ok = (cols[got] = desc_get(st->in, &len)) != NULL;
	ok = ok && (nested = desc_get(st->in, &len)) != NULL;
	if (ok)
		st->data_off = ftell(st->in);
	ok = ok && strcmp(core, st->desc.core) == 0;
	for (int i = 0; ok && i < st->desc.ncols; i++)
		ok = st->map[i] >= 0 && st->map[i] < (int) n && strcmp(cols[st->map[i]], st->desc.col[i]) == 0;
	ok = ok && nested_contained(st->desc.nested, nested);
	if (axr_test_desc_mismatch)
		ok = false;
	if (!ok)
		elog(LOG, "axr: description mismatch%s for %016llx%016llx", axr_test_desc_mismatch ? " (forced)" : "",
			 (unsigned long long) st->key.h1, (unsigned long long) st->key.h2);
	if (core)
		pfree(core);
	if (nested)
		pfree(nested);
	for (int i = 0; i < got; i++)
		if (cols[i])
			pfree(cols[i]);
	INSTR_TIME_SET_CURRENT(t1);
	INSTR_TIME_SUBTRACT(t1, t0);
	cur_stats.desc_checks++;
	if (!ok)
		cur_stats.desc_mismatches++;
	LWLockAcquire(axr_shared->lock, LW_EXCLUSIVE);
	axr_shared->desc_checks++;
	if (!ok)
		axr_shared->desc_mismatches++;
	axr_shared->desc_bytes += ftell(st->in);
	axr_shared->desc_ms += INSTR_TIME_GET_MILLISEC(t1);
	LWLockRelease(axr_shared->lock);
	return ok;
}

static void
axr_begin(CustomScanState *node, EState *estate, int eflags)
{
	AxrScanState *st = (AxrScanState *) node;
	CustomScan *cs = (CustomScan *) node->ss.ps.plan;
	Plan	   *child = linitial(cs->custom_plans);

	node->custom_ps = list_make1(ExecInitNode(child, estate, eflags));

	/*
	 * Store passes the child's slot through and Reuse may fall back to the child, so the type of the slot we
	 * return is not fixed: make parents compile generic (non slot-type-specialized) fetch steps. Parents
	 * initialize their expressions after their children, i.e. after this point.
	 */
	node->ss.ps.resultopsfixed = false;

	st->explain_only = (eflags & EXEC_FLAG_EXPLAIN_ONLY) != 0;
	if (st->explain_only)
		return;

	if (!st->is_store)
	{
		AxrEntry   *e;
		uint64		fid = 0;
		bool		wait = false;

		if (axr_reads_allowed(estate->es_snapshot, estate->es_plannedstmt))	/* e.g. a cached plan run while a writer is open */
		{
			LWLockAcquire(axr_shared->lock, LW_EXCLUSIVE);
			e = hash_search(axr_hash, &st->key, HASH_FIND, NULL);
			if (e && e->state == AXR_READY)
				fid = hit_locked(e, 0);
			else if (e && e->state == AXR_BUILDING && e->builder_pid != MyProcPid && can_wait())
				wait = true;	/* planned against an in-flight build (executor init: we own no build yet) */
			LWLockRelease(axr_shared->lock);
		}
		if (wait)
			(void) wait_for_build(&st->key, &fid);
		if (fid)
		{
			char		p[MAXPGPATH];

			axr_file_path(fid, p, sizeof(p), false);
			st->in = AllocateFile(p, PG_BINARY_R);	/* unlinked-but-open files stay readable */
			if (st->in && !desc_check(st))
			{
				FreeFile(st->in);	/* a different result under the same hash: recompute */
				st->in = NULL;
			}
		}
		if (st->in == NULL)
		{
			cur_stats.fallbacks++;
			st->fallback = true;
			LWLockAcquire(axr_shared->lock, LW_EXCLUSIVE);
			axr_shared->fallbacks++;
			LWLockRelease(axr_shared->lock);
		}
		return;
	}

	/* store: the key is claimed lazily on the first ExecCustomScan call (never-executed nodes cost nothing) */
}

/* serve a READY entry's file from a Store node (same key, hence the same layout); on failure just pass through */
static void
store_open_reader(AxrScanState *st, uint64 fid)
{
	char		p[MAXPGPATH];

	axr_file_path(fid, p, sizeof(p), false);
	st->in = AllocateFile(p, PG_BINARY_R);
	if (st->in && !desc_check(st))
	{
		FreeFile(st->in);		/* a different result under the same hash: compute it, without storing */
		st->in = NULL;
	}
	st->reading = (st->in != NULL);
}

/*
 * Claim the key (BUILDING) and open the temp file. If the entry became READY since planning, serve its file; if
 * another backend is building it, wait for that build (axr.inflight) and serve its file, or build it ourselves if
 * the builder gave up; otherwise (cannot wait, timeout, hash full) just pass through.
 */
static void
store_claim(AxrScanState *st)
{
	EState	   *estate = st->css.ss.ps.state;

	if (!axr_reads_allowed(estate->es_snapshot, estate->es_plannedstmt))
		return;					/* a writer is open or recently ended: pass through without storing */
	for (;;)
	{
		AxrEntry   *e;
		bool		found;
		uint64		fid = 0;
		bool		wait = false;

		LWLockAcquire(axr_shared->lock, LW_EXCLUSIVE);
		e = hash_search(axr_hash, &st->key, HASH_ENTER_NULL, &found);
		if (e && (!found || e->state == AXR_GHOST))
		{
			if (found)
				axr_shared->n_ghost--;	/* re-built after eviction */
			e->state = AXR_BUILDING;
			e->builder_pid = MyProcPid;
			e->file_id = axr_shared->next_file_id++;
			e->nrows = e->nbytes = e->hits = 0;
			e->build_ms = 0;
			e->last_access = e->created = GetCurrentTimestamp();
			e->hit_ms_saved = 0;
			e->est_cost = st->est_cost;
			e->est_rows = st->est_rows;
			e->est_width = st->est_width;
			e->node_tag = st->node_tag;
			e->sig = st->sig;
			e->nrels = stmt_relids(estate->es_plannedstmt, e->relids, AXR_ENTRY_RELS);	/* -1: all */
			strlcpy(e->task, axr_task ? axr_task : "", sizeof(e->task));
			core_add_locked(&e->sig.core, &e->key);	/* visible to planners as in-flight */
			st->file_id = e->file_id;
			st->building = true;
		}
		else if (e && e->state == AXR_READY)
			fid = hit_locked(e, 0);
		else if (e && e->state == AXR_BUILDING && e->builder_pid != MyProcPid && can_wait())
			wait = true;
		LWLockRelease(axr_shared->lock);
		if (wait && wait_for_build(&st->key, &fid) == WAIT_GONE)
			continue;
		if (fid)
			store_open_reader(st, fid);
		break;
	}
	if (st->building)
	{
		MemoryContext old = MemoryContextSwitchTo(TopMemoryContext);
		AxrPendingBuild *pb = palloc0(sizeof(AxrPendingBuild));

		axr_file_path(st->file_id, st->tmp_path, sizeof(st->tmp_path), true);
		pb->key = st->key;
		strlcpy(pb->tmp_path, st->tmp_path, sizeof(pb->tmp_path));
		axr_pending = lappend(axr_pending, pb);
		MemoryContextSwitchTo(old);
		st->out = AllocateFile(st->tmp_path, PG_BINARY_W);
		if (st->out == NULL)
			ereport(ERROR, (errcode_for_file_access(), errmsg("axr: could not create \"%s\": %m", st->tmp_path)));
		desc_write(st->out, &st->desc);
	}
}

static void
forget_pending(AxrKey *key)
{
	ListCell   *lc;

	foreach(lc, axr_pending)
	{
		AxrPendingBuild *pb = lfirst(lc);

		if (pb->key.h1 == key->h1 && pb->key.h2 == key->h2)
		{
			axr_pending = foreach_delete_current(axr_pending, lc);
			pfree(pb);
			return;
		}
	}
}

static void
store_publish(AxrScanState *st)
{
	char		final_path[MAXPGPATH];
	double		ms;
	AxrEntry   *e;

	if (FreeFile(st->out) != 0)
		ereport(ERROR, (errcode_for_file_access(), errmsg("axr: could not close \"%s\": %m", st->tmp_path)));
	st->out = NULL;
	ms = INSTR_TIME_GET_MILLISEC(st->child_time);
	cur_stats.store_ms += ms;
	cur_stats.bytes_written += st->nbytes;
	axr_file_path(st->file_id, final_path, sizeof(final_path), false);

	LWLockAcquire(axr_shared->lock, LW_EXCLUSIVE);
	e = hash_search(axr_hash, &st->key, HASH_FIND, NULL);
	if (e && e->state == AXR_BUILDING && e->builder_pid == MyProcPid && axr_policy == AXR_POLICY_COST &&
		ms < axr_admit_ratio * axr_read_ms_per_mb * ((double) st->nbytes / (1024 * 1024)))
	{
		/* reading it back would cost about as much as recomputing it: remember the verdict, drop the file */
		core_remove_locked(&e->sig.core, &e->key);
		e->state = AXR_REJECTED;
		e->nrows = st->nrows;
		e->nbytes = st->nbytes;
		e->build_ms = ms;
		axr_shared->rejected++;
		event_locked('R', e, 0);
	}
	else if (e && e->state == AXR_BUILDING && e->builder_pid == MyProcPid &&
			 st->nbytes <= (int64) axr_budget_mb * 1024 * 1024)
	{
		axr_evict_locked(st->nbytes);
		if (rename(st->tmp_path, final_path) == 0)
		{
			core_add_locked(&e->sig.core, &e->key);
			cur_stats.published++;
			e->state = AXR_READY;
			e->nrows = st->nrows;
			e->nbytes = st->nbytes;
			e->build_ms = ms;
			e->prio = gdsf_prio(e);
			e->last_access = GetCurrentTimestamp();
			axr_shared->total_bytes += st->nbytes;
			axr_shared->n_ready++;
			axr_shared->stores++;
			event_locked('P', e, 0);
		}
		else
		{
			core_remove_locked(&e->sig.core, &e->key);
			(void) hash_search(axr_hash, &st->key, HASH_REMOVE, NULL);
			axr_shared->store_aborts++;
		}
	}
	else
	{
		if (e && e->state == AXR_BUILDING && e->builder_pid == MyProcPid)
		{
			core_remove_locked(&e->sig.core, &e->key);
			(void) hash_search(axr_hash, &st->key, HASH_REMOVE, NULL);
		}
		axr_shared->store_aborts++;
	}
	LWLockRelease(axr_shared->lock);
	ConditionVariableBroadcast(&axr_shared->cv);
	(void) unlink(st->tmp_path);	/* no-op after a successful rename */
	forget_pending(&st->key);
	st->building = false;
}

typedef enum
{
	ABORT_PARTIAL,
	ABORT_RESCAN,
	ABORT_BUDGET,
	ABORT_SIZE
}			AbortReason;

static void
store_abort(AxrScanState *st, AbortReason why)
{
	if (!st->building)
		return;
	if (st->out)
	{
		FreeFile(st->out);
		st->out = NULL;
	}
	(void) unlink(st->tmp_path);
	LWLockAcquire(axr_shared->lock, LW_EXCLUSIVE);
	{
		AxrEntry   *e = hash_search(axr_hash, &st->key, HASH_FIND, NULL);

		if (e && e->state == AXR_BUILDING && e->builder_pid == MyProcPid)
		{
			core_remove_locked(&e->sig.core, &e->key);
			if (why == ABORT_SIZE)
			{
				/* too large to be worth keeping: remember, so that it is not written again */
				e->state = AXR_REJECTED;
				e->nbytes = st->nbytes;
				event_locked('R', e, 0);
			}
			else
				(void) hash_search(axr_hash, &st->key, HASH_REMOVE, NULL);
		}
	}
	axr_shared->store_aborts++;
	cur_stats.aborted++;
	if (why == ABORT_PARTIAL)
		axr_shared->abort_partial++;
	else if (why == ABORT_RESCAN)
		axr_shared->abort_rescan++;
	else if (why == ABORT_SIZE)
		axr_shared->abort_size++;
	else
		axr_shared->abort_budget++;
	LWLockRelease(axr_shared->lock);
	ConditionVariableBroadcast(&axr_shared->cv);
	forget_pending(&st->key);
	st->building = false;
}

/* next tuple of the open cache file, projected to the node's output if needed */
static TupleTableSlot *
read_next(CustomScanState *node)
{
	AxrScanState *st = (AxrScanState *) node;
	TupleTableSlot *slot = node->ss.ss_ScanTupleSlot;
	uint32		len;
	MinimalTuple mt;

	if (fread(&len, sizeof(len), 1, st->in) != 1)
		return ExecClearTuple(slot);
	mt = (MinimalTuple) palloc(len);
	if (fread(mt, len, 1, st->in) != 1)
		ereport(ERROR, (errcode_for_file_access(), errmsg("axr: truncated cache file")));
	cur_stats.rows_read++;
	cur_stats.bytes_read += len + sizeof(len);
	ExecStoreMinimalTuple(mt, slot, true);
	if (node->ss.ps.ps_ProjInfo)
	{
		ExprContext *econtext = node->ss.ps.ps_ExprContext;

		ResetExprContext(econtext);
		econtext->ecxt_scantuple = slot;
		return ExecProject(node->ss.ps.ps_ProjInfo);
	}
	return slot;
}

static TupleTableSlot *
axr_exec_store(CustomScanState *node)
{
	AxrScanState *st = (AxrScanState *) node;
	PlanState  *child = linitial(node->custom_ps);
	TupleTableSlot *slot;

	if (!st->started)
	{
		st->started = true;
		if (!st->explain_only)
			store_claim(st);
	}
	if (st->reading)
		return read_next(node);
	if (st->building)
	{
		/* time only the child: in a pipelined position the parent's work is interleaved and is not avoided */
		instr_time	t0,
					t1;

		INSTR_TIME_SET_CURRENT(t0);
		slot = ExecProcNode(child);
		INSTR_TIME_SET_CURRENT(t1);
		INSTR_TIME_ACCUM_DIFF(st->child_time, t1, t0);
	}
	else
		slot = ExecProcNode(child);
	if (TupIsNull(slot))
	{
		if (st->building && !st->done)
			store_publish(st);
		st->done = true;
		return NULL;
	}
	if (st->building)
	{
		bool		should_free;
		MinimalTuple mt = ExecFetchSlotMinimalTuple(slot, &should_free);
		uint32		len = mt->t_len;

		if (fwrite(&len, sizeof(len), 1, st->out) != 1 || fwrite(mt, len, 1, st->out) != 1)
			ereport(ERROR, (errcode_for_file_access(), errmsg("axr: write failed: %m")));
		st->nrows++;
		st->nbytes += len + sizeof(len);
		if (should_free)
			pfree(mt);
		if (axr_max_entry_mb > 0 && st->nbytes > (int64) axr_max_entry_mb * 1024 * 1024)
			store_abort(st, ABORT_SIZE);	/* above the per-entry cap: stop materializing, keep streaming */
		else if (st->nbytes > (int64) axr_budget_mb * 1024 * 1024)
			store_abort(st, ABORT_BUDGET);	/* too large to keep: stop materializing, keep streaming */
	}
	return slot;
}

static TupleTableSlot *
axr_exec_reuse(CustomScanState *node)
{
	AxrScanState *st = (AxrScanState *) node;

	if (st->fallback)
		return ExecProcNode(linitial(node->custom_ps));
	return read_next(node);
}

static void
axr_end(CustomScanState *node)
{
	AxrScanState *st = (AxrScanState *) node;

	if (st->is_store)
		store_abort(st, ABORT_PARTIAL);	/* not fully consumed (e.g. LIMIT): discard */
	if (st->in)
	{
		FreeFile(st->in);
		st->in = NULL;
	}
	ExecEndNode(linitial(node->custom_ps));
}

static void
axr_rescan(CustomScanState *node)
{
	AxrScanState *st = (AxrScanState *) node;

	if (st->is_store && st->reading)
	{
		if (fseek(st->in, st->data_off, SEEK_SET) != 0)
			ereport(ERROR, (errcode_for_file_access(), errmsg("axr: seek failed: %m")));
		return;
	}
	if (st->is_store)
	{
		/* a rescan re-produces the same rows; stop materializing to avoid duplicates */
		store_abort(st, ABORT_RESCAN);
		st->started = false;	/* do not re-claim: a rescan reproduces the same rows */
		st->explain_only = true;
		ExecReScan(linitial(node->custom_ps));
		return;
	}
	if (st->fallback)
		ExecReScan(linitial(node->custom_ps));
	else if (st->in && fseek(st->in, st->data_off, SEEK_SET) != 0)
		ereport(ERROR, (errcode_for_file_access(), errmsg("axr: seek failed: %m")));
}

static void
axr_explain(CustomScanState *node, List *ancestors, ExplainState *es)
{
	AxrScanState *st = (AxrScanState *) node;
	char		buf[40];

	snprintf(buf, sizeof(buf), "%016llx%016llx", (unsigned long long) st->key.h1, (unsigned long long) st->key.h2);
	ExplainPropertyText("AXR signature", buf, es);
	if (!st->is_store && st->fallback)
		ExplainPropertyText("AXR fallback", "true", es);
	if (st->is_store && st->reading)
		ExplainPropertyText("AXR served from in-flight build", "true", es);
}

/* ---------------- SQL-callable ---------------- */
PG_FUNCTION_INFO_V1(axr_stats);
PG_FUNCTION_INFO_V1(axr_reset);
PG_FUNCTION_INFO_V1(axr_last);
PG_FUNCTION_INFO_V1(axr_entries);

/* JSON array describing every READY entry (for offline policy analysis) */
Datum
axr_entries(PG_FUNCTION_ARGS)
{
	StringInfoData b;
	HASH_SEQ_STATUS st;
	AxrEntry   *e;
	bool		first = true;

	if (!axr_shared)
		ereport(ERROR, (errmsg("axr must be loaded via shared_preload_libraries")));
	initStringInfo(&b);
	appendStringInfoChar(&b, '[');
	LWLockAcquire(axr_shared->lock, LW_SHARED);
	hash_seq_init(&st, axr_hash);
	while ((e = hash_seq_search(&st)) != NULL)
	{
		if (e->state != AXR_READY)
			continue;
		appendStringInfo(&b, "%s{\"key\": \"%016llx%016llx\", \"task\": \"%s\", \"node_tag\": %d, \"ncols\": %d, "
						 "\"nrows\": " INT64_FORMAT ", \"nbytes\": " INT64_FORMAT ", \"build_ms\": %.1f, "
						 "\"hits\": " INT64_FORMAT ", \"hit_ms_saved\": %.1f, \"est_cost\": %.1f, \"est_rows\": %.0f, "
						 "\"est_width\": %d, \"age_s\": %.1f}",
						 first ? "" : ", ", (unsigned long long) e->key.h1, (unsigned long long) e->key.h2, e->task,
						 e->node_tag, e->sig.ncols, e->nrows, e->nbytes, e->build_ms, e->hits, e->hit_ms_saved,
						 e->est_cost, e->est_rows, e->est_width,
						 (double) (GetCurrentTimestamp() - e->created) / 1e6);
		first = false;
	}
	LWLockRelease(axr_shared->lock);
	appendStringInfoChar(&b, ']');
	PG_RETURN_TEXT_P(cstring_to_text(b.data));
}

/* statistics of the previous statement executed by this backend */
Datum
axr_last(PG_FUNCTION_ARGS)
{
	AxrStmtStats *s = &last_stats;
	StringInfoData w;

	initStringInfo(&w);
	for (int i = 0; i < lengthof(why_names); i++)
		appendStringInfo(&w, "%s\"%s\": [%d, %.0f]", i ? ", " : "", why_names[i], s->why_n[i], s->why_cost[i]);
	appendStringInfoString(&w, ", \"unsupported_by\": {");
	for (int i = 0; i < AXR_NFAIL; i++)
		appendStringInfo(&w, "%s\"%s\": [%d, %.0f]", i ? ", " : "", fail_names[i], s->unsup_n[i], s->unsup_cost[i]);
	appendStringInfoChar(&w, '}');
	PG_RETURN_TEXT_P(cstring_to_text(psprintf(
		"{\"why\": {%s}, \"planned_reuse\": %d, \"planned_superset\": %d, \"planned_store\": %d, "
		"\"bytes_written\": " INT64_FORMAT ", \"bytes_read\": " INT64_FORMAT ", \"rows_read\": " INT64_FORMAT
		", \"published\": %d, \"aborted\": %d, \"fallbacks\": %d, \"store_ms\": %.1f, \"planned_inflight\": %d"
		", \"waits\": %d, \"wait_hits\": %d, \"wait_ms\": %.1f, \"desc_checks\": %d, \"desc_mismatches\": %d}",
		w.data, s->planned_reuse, s->planned_superset, s->planned_store, s->bytes_written, s->bytes_read,
		s->rows_read, s->published, s->aborted, s->fallbacks, s->store_ms, s->planned_inflight,
		s->waits, s->wait_hits, s->wait_ms, s->desc_checks, s->desc_mismatches)));
}

static int
open_rel_writers_locked(void)
{
	int			n = 0;

	for (int i = 0; i < AXR_REL_SLOTS; i++)
		n += axr_shared->rels[i].n_open;
	return n;
}

Datum
axr_stats(PG_FUNCTION_ARGS)
{
	StringInfoData b;

	if (!axr_shared)
		ereport(ERROR, (errmsg("axr must be loaded via shared_preload_libraries")));
	initStringInfo(&b);
	LWLockAcquire(axr_shared->lock, LW_SHARED);
	appendStringInfo(&b, "{\"entries_ready\": " INT64_FORMAT ", \"bytes\": " INT64_FORMAT ", \"stores\": " INT64_FORMAT
					 ", \"store_aborts\": " INT64_FORMAT ", \"abort_partial\": " INT64_FORMAT ", \"abort_rescan\": " INT64_FORMAT
					 ", \"abort_budget\": " INT64_FORMAT ", \"abort_size\": " INT64_FORMAT ", \"rejected\": " INT64_FORMAT ", \"hits\": " INT64_FORMAT ", \"fallbacks\": " INT64_FORMAT
					 ", \"evictions\": " INT64_FORMAT ", \"saved_build_ms\": %.1f, \"superset_hits\": " INT64_FORMAT
					 ", \"waits\": " INT64_FORMAT ", \"wait_hits\": " INT64_FORMAT ", \"wait_ms\": %.1f"
					 ", \"ghosts\": " INT64_FORMAT ", \"ghost_hits\": " INT64_FORMAT
					 ", \"open_writers\": %d, \"writer_clears\": " INT64_FORMAT
					 ", \"rel_registrations\": " INT64_FORMAT ", \"rel_removed\": " INT64_FORMAT
					 ", \"global_fallbacks\": " INT64_FORMAT ", \"open_rel_writers\": %d"
					 ", \"desc_checks\": " INT64_FORMAT ", \"desc_mismatches\": " INT64_FORMAT
					 ", \"desc_bytes\": " INT64_FORMAT ", \"desc_ms\": %.3f}",
					 axr_shared->n_ready, axr_shared->total_bytes, axr_shared->stores, axr_shared->store_aborts,
					 axr_shared->abort_partial, axr_shared->abort_rescan, axr_shared->abort_budget, axr_shared->abort_size,
					 axr_shared->rejected,
					 axr_shared->hits,
					 axr_shared->fallbacks, axr_shared->evictions, axr_shared->saved_build_ms,
					 axr_shared->superset_hits, axr_shared->waits, axr_shared->wait_hits, axr_shared->wait_ms,
					 axr_shared->n_ghost, axr_shared->ghost_hits, axr_shared->n_writers, axr_shared->writer_clears,
					 axr_shared->rel_registrations, axr_shared->rel_removed, axr_shared->global_fallbacks,
					 open_rel_writers_locked(),
					 axr_shared->desc_checks, axr_shared->desc_mismatches, axr_shared->desc_bytes,
					 axr_shared->desc_ms);
	LWLockRelease(axr_shared->lock);
	PG_RETURN_TEXT_P(cstring_to_text(b.data));
}

Datum
axr_reset(PG_FUNCTION_ARGS)
{
	if (!axr_shared)
		ereport(ERROR, (errmsg("axr must be loaded via shared_preload_libraries")));
	LWLockAcquire(axr_shared->lock, LW_EXCLUSIVE);
	axr_clear_locked();
	axr_shared->stores = axr_shared->store_aborts = axr_shared->hits = 0;
	axr_shared->abort_partial = axr_shared->abort_rescan = axr_shared->abort_budget = 0;
	axr_shared->abort_size = 0;
	axr_shared->rejected = 0;
	axr_shared->ghost_hits = 0;
	axr_shared->fallbacks = axr_shared->evictions = 0;
	axr_shared->desc_checks = axr_shared->desc_mismatches = axr_shared->desc_bytes = 0;
	axr_shared->desc_ms = 0;
	axr_shared->saved_build_ms = 0;
	axr_shared->superset_hits = 0;
	axr_shared->waits = axr_shared->wait_hits = 0;
	axr_shared->wait_ms = 0;
	LWLockRelease(axr_shared->lock);
	ConditionVariableBroadcast(&axr_shared->cv);
	PG_RETURN_VOID();
}

/* ---------------- module init ---------------- */
void
_PG_init(void)
{
	if (!process_shared_preload_libraries_in_progress)
		ereport(ERROR, (errmsg("axr must be loaded via shared_preload_libraries")));

	DefineCustomEnumVariable("axr.mode", "off | stmt (statement-level exact cache) | subplan (subtree reuse)",
							 NULL, &axr_mode, AXR_MODE_OFF, axr_mode_options, PGC_USERSET, 0, NULL, NULL, NULL);
	DefineCustomRealVariable("axr.min_cost", "Minimum estimated total cost for a subtree to be stored or reused.",
							 NULL, &axr_min_cost, 10000.0, 0.0, 1e15, PGC_USERSET, 0, NULL, NULL, NULL);
	DefineCustomIntVariable("axr.budget_mb", "Byte budget of materialized results (LRU eviction).",
							NULL, &axr_budget_mb, 4096, 1, INT_MAX / 2, PGC_SIGHUP, GUC_UNIT_MB, NULL, NULL, NULL);
	DefineCustomIntVariable("axr.max_entries", "Maximum number of cache entries.",
							NULL, &axr_max_entries, 8192, 16, 1 << 20, PGC_POSTMASTER, 0, NULL, NULL, NULL);
	DefineCustomStringVariable("axr.task", "Task tag of this session (set by the agent harness).",
							   NULL, &axr_task, "", PGC_USERSET, 0, NULL, NULL, NULL);
	DefineCustomBoolVariable("axr.verbose", "Log signatures and rewrite decisions.",
							 NULL, &axr_verbose, false, PGC_SUSET, 0, NULL, NULL, NULL);
	DefineCustomBoolVariable("axr.event_log", "Append publish/hit/evict events to $PGDATA/axr_events.csv.",
							 NULL, &axr_event_log, false, PGC_SUSET, 0, NULL, NULL, NULL);
	DefineCustomEnumVariable("axr.policy", "Admission: all | cost (keep only results cheaper to read than recompute).",
							 NULL, &axr_policy, AXR_POLICY_COST, axr_policy_options, PGC_USERSET, 0, NULL, NULL, NULL);
	DefineCustomRealVariable("axr.min_density", "Cost policy: minimum estimated cost per estimated output byte.",
							 NULL, &axr_min_density, 1e-3, 0.0, 1e9, PGC_USERSET, 0, NULL, NULL, NULL);
	DefineCustomRealVariable("axr.read_ms_per_mb", "Cost policy: time to read back one MB of materialized result.",
							 NULL, &axr_read_ms_per_mb, 1.0, 0.0, 1e6, PGC_USERSET, 0, NULL, NULL, NULL);
	DefineCustomRealVariable("axr.admit_ratio", "Cost policy: keep a result if build time >= ratio x read-back time.",
							 NULL, &axr_admit_ratio, 2.0, 0.0, 1e6, PGC_USERSET, 0, NULL, NULL, NULL);
	DefineCustomIntVariable("axr.max_entry_mb", "Do not keep results larger than this (0 = no cap); remembered.",
							NULL, &axr_max_entry_mb, 0, 0, INT_MAX / 2, PGC_USERSET, GUC_UNIT_MB, NULL, NULL, NULL);
	DefineCustomEnumVariable("axr.evict", "Eviction: lru | gdsf (benefit per byte x frequency, with aging).",
							 NULL, &axr_evict, 0, axr_evict_options, PGC_USERSET, 0, NULL, NULL, NULL);
	DefineCustomEnumVariable("axr.coverage", "basic (no parameterized plans/sub-queries) | full",
							 NULL, &axr_coverage, 1, axr_coverage_options, PGC_USERSET, 0, NULL, NULL, NULL);
	DefineCustomBoolVariable("axr.superset", "Reuse cached results whose columns are a superset of the needed ones.",
							 NULL, &axr_superset, true, PGC_USERSET, 0, NULL, NULL, NULL);
	DefineCustomBoolVariable("axr.inflight", "Reuse results that another session is still building (wait for them).",
							 NULL, &axr_inflight, true, PGC_USERSET, 0, NULL, NULL, NULL);
	DefineCustomIntVariable("axr.wait_timeout_ms", "Stop waiting for an in-flight build after this long (0 = no limit).",
							NULL, &axr_wait_timeout_ms, 300000, 0, INT_MAX, PGC_USERSET, GUC_UNIT_MS, NULL, NULL, NULL);
	DefineCustomBoolVariable("axr.test_desc_mismatch", "Tests: treat every comparison of a stored description as a "
							 "mismatch (the reader recomputes).",
							 NULL, &axr_test_desc_mismatch, false, PGC_SUSET, 0, NULL, NULL, NULL);
	DefineCustomEnumVariable("axr.invalidation", "Writes clear the whole cache (global) or only the entries that "
							 "depend on a written relation (table).",
							 NULL, &axr_invalidation, 0, axr_invalidation_options, PGC_POSTMASTER, 0, NULL, NULL, NULL);
	MarkGUCPrefixReserved("axr");

	axr_reuse_plan_methods.CustomName = "AXR Reuse";
	axr_reuse_plan_methods.CreateCustomScanState = axr_create_reuse_state;
	axr_store_plan_methods.CustomName = "AXR Store";
	axr_store_plan_methods.CreateCustomScanState = axr_create_store_state;
	RegisterCustomScanMethods(&axr_reuse_plan_methods);
	RegisterCustomScanMethods(&axr_store_plan_methods);

	axr_reuse_exec_methods.CustomName = "AXR Reuse";
	axr_reuse_exec_methods.BeginCustomScan = axr_begin;
	axr_reuse_exec_methods.ExecCustomScan = axr_exec_reuse;
	axr_reuse_exec_methods.EndCustomScan = axr_end;
	axr_reuse_exec_methods.ReScanCustomScan = axr_rescan;
	axr_reuse_exec_methods.ExplainCustomScan = axr_explain;
	axr_store_exec_methods = axr_reuse_exec_methods;
	axr_store_exec_methods.CustomName = "AXR Store";
	axr_store_exec_methods.ExecCustomScan = axr_exec_store;

	prev_shmem_request_hook = shmem_request_hook;
	shmem_request_hook = axr_shmem_request;
	prev_shmem_startup_hook = shmem_startup_hook;
	shmem_startup_hook = axr_shmem_startup;
	prev_planner_hook = planner_hook;
	planner_hook = axr_planner;
	prev_ProcessUtility = ProcessUtility_hook;
	ProcessUtility_hook = axr_ProcessUtility;
	prev_ExecutorStart = ExecutorStart_hook;
	ExecutorStart_hook = axr_ExecutorStart;
	RegisterXactCallback(axr_xact_callback, NULL);
}
