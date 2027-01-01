/*
 * The hot loops of the grid signal router (path_search.py, grid.py, close_cells.py), called through sigsearch.py:
 *   sig_search_run  the A* search, twin of Search
 *   sig_cover       the cells a route keeps others off, twin of Grid.cells_within for circles and capsules
 *   sig_count       add to or take from per-cell counts, twin of count_cells
 *   sig_mark        record who blocks cells, twin of mark_cells
 *   sig_raise       raise prices of cells, twin of explain._raise
 *   sig_beside      the cells copper beside a slot keeps others off, twin of CloseCells._beside (Ways.within in slots.py)
 *
 * Each returns what its Python twin does, bit for bit: the same IEEE double operations in the same order, and
 * states leave the search queue in the same total order (f, g, state, came). So build it without -ffast-math and
 * with -ffp-contract=off, and change the twins together (test_sigsearch.py compares them).
 *
 * Unlike the Python search this one needs no whole-board masks: a cell is judged when the search first sees it.
 *
 * Memory: the caller owns every buffer. Nothing is allocated, freed or kept here, so there is nothing to leak, and
 * calls with different buffers may run in parallel. Every index from the caller is range-checked and every write
 * stays within the length given for its buffer. What C can't check is the caller's promise: pointers to live
 * buffers of those lengths, one item per cell in the per-cell arrays, and finite costs that are not negative.
 */
#include <math.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define LAYERS 2
#define DIRS 8
#define BUCKETS 16384               /* queue buckets of 1 / BUCKETS_PER_MM each; the last takes all that is dearer */
#define BUCKETS_PER_MM 32.0         /* fastest of 2 .. 64 on real searches */
#define MAX_STATES (INT32_MAX / 16) /* a state and its direction share an int32 in the queue */

#define MULTI 0xFFFFu /* owner of a cell that several nets, or something without a net, block */
#define FLAG_GOAL 1u
#define FLAG_THT 2u
#define FLAGS 3u
#define GEN_SHIFT 2u

enum { ERR_ARG = -1, ERR_SPACE = -2 }; /* bad input; no room in the queue or the path */

/* What the search knows of a state (layer * n + cell). Valid only when tag holds this search's generation. */
typedef struct {
    double g;       /* cheapest cost found so far */
    int32_t parent; /* state it was reached from, -1 at a start */
    uint32_t tag;   /* generation << GEN_SHIFT | flags */
} sig_node;

/* A queued state. Ordered by f, then g, then key: Python's order of the tuples (f, g, state, came). */
typedef struct {
    double f;
    double g;
    int32_t key;  /* state * 16 + came + 1, came = -1 for no direction */
    int32_t next; /* next entry of the same bucket, -1 at the end */
} sig_entry;

/* One search. sigsearch.py mirrors this layout; sig_search_size() lets it check that. */
typedef struct {
    /* the grid, one item per cell (cell = iy * nx + ix); hist and vhist only with negotiated != 0 */
    const uint16_t *fixed[LAYERS]; /* who blocks a track centre: 0 nobody, a net id, or 0xFFFF several */
    const uint16_t *occ[LAYERS];   /* how many routes keep a track centre off */
    const uint16_t *vfixed;        /* the same two for via centres */
    const uint16_t *vocc;
    const float *hist[LAYERS]; /* congestion history */
    const float *vhist;
    const float *dear; /* what a track costs more in a cell, on either layer; NULL: nothing */
    /* where to search */
    const int32_t *starts; /* states */
    const int32_t *goals;  /* states */
    const int32_t *tht;    /* cells where changing layer is free */
    /* scratch and result */
    sig_node *nodes; /* LAYERS * nx * ny, zeroed once, then reused with a new generation */
    sig_entry *pool; /* queue_cap entries waiting in buckets */
    sig_entry *heap; /* queue_cap entries of the bucket being emptied */
    int32_t *path;   /* out: states from a start to a goal */
    /* costs */
    double step[LAYERS][DIRS];
    double turn[DIRS]; /* by change of direction, modulo 8 */
    double via;
    double soft; /* for a cell another route blocks; negative: such a cell is closed */
    double pres; /* negotiated: per route that keeps a cell */
    double hcell;
    int32_t nx, ny;
    int32_t n_starts, n_goals, n_tht;
    int32_t queue_cap, path_cap;
    int32_t max_expand;
    uint32_t generation; /* 1 .. 2^30 - 1, never used before with these nodes */
    uint16_t net;
    uint16_t negotiated;
} sig_search;

/*
 * A running search. The queue has two stages, which keeps the sorted part small enough for the CPU cache: entries
 * wait unsorted in the bucket of their f, and only the bucket being emptied is a binary heap. A bucket holds nothing
 * dearer than the next one does, so the order is that of one big heap.
 */
typedef struct {
    const sig_search *s;
    int32_t n;              /* cells per layer */
    uint32_t tag;           /* of this search's nodes, without flags */
    int32_t x0, x1, y0, y1; /* box around the goal cells */
    int32_t pushed;         /* entries queued so far: bounds both the pool and the heap */
    int32_t pooled;
    int32_t heap_len;
    int32_t bucket; /* the one in the heap, -1 before the first */
    int32_t heads[BUCKETS];
} run_state;

/* Moves in the order of DIRS in grid.py: east, then round by 45 degrees. */
static const int32_t DX[DIRS] = {1, 1, 0, -1, -1, -1, 0, 1};
static const int32_t DY[DIRS] = {0, 1, 1, 1, 0, -1, -1, -1};
static const double SQRT2 = 1.4142135623730951;

/* A grid of square cells: cell (ix, iy) has its centre at x0 + (ix + 0.5) * cell, and so on. */
typedef struct {
    double x0, y0, cell;
    int32_t nx, ny;
} sig_grid;

/* The points closer than r to the segment (x1, y1) - (x2, y2). */
typedef struct {
    double x1, y1, x2, y2, r;
} sig_capsule;

/* What a way along the surface goes round, and where from (Ways in slots.py). Points are x, y in mm. */
typedef struct {
    const double *corners; /* of all cut-outs, one after the other */
    const double *boxes;   /* x0, y0, x1, y1 round each cut-out */
    const int32_t *first;  /* n_slots + 1: where the corners of each begin */
    const double *core;    /* the copper's straight pieces: x1, y1, x2, y2 */
    const double *bends;   /* length of the way so far, x, y: the corners reached, nearest first */
    const double *shadows; /* x0, y0, x1, y1: boxes that hold every hidden cell and its neighbours */
    double reach;          /* cells closer than this, along the surface, are kept */
    double block;          /* places this near to the middle of their block are judged together */
    double on_side;        /* a point this near to a side lies on it */
    double graze;          /* mm2, and mm added to the size of a block */
    int32_t n_slots, n_core, n_bends, n_shadows;
} sig_ways;

/* Sizes and field offsets for sigsearch.py to compare with its own idea of the layout, in the order of _layout(). */
#define AT(field) offsetof(sig_search, field)
extern const size_t sig_layout[];
const size_t sig_layout[] = {
    sizeof(sig_node), sizeof(sig_entry), sizeof(sig_grid), sizeof(sig_capsule), sizeof(sig_search),
    AT(fixed), AT(occ), AT(vfixed), AT(vocc), AT(hist), AT(vhist), AT(dear), AT(starts), AT(goals), AT(tht),
    AT(nodes), AT(pool), AT(heap), AT(path), AT(step), AT(turn), AT(via), AT(soft), AT(pres), AT(hcell),
    AT(nx), AT(ny), AT(n_starts), AT(n_goals), AT(n_tht), AT(queue_cap), AT(path_cap), AT(max_expand),
    AT(generation), AT(net), AT(negotiated),
    sizeof(sig_ways), offsetof(sig_ways, reach), offsetof(sig_ways, n_slots), offsetof(sig_ways, n_shadows),
};

int32_t sig_search_run(const sig_search *s);
int32_t sig_count(uint16_t *counts, size_t n, const uint32_t *cells, size_t n_cells, int32_t step);
int32_t sig_mark(uint16_t *owners, size_t n, const uint32_t *cells, size_t n_cells, uint16_t owner);
int32_t sig_raise(float *prices, size_t n, const uint32_t *cells, size_t n_cells, double price);
int32_t sig_cover(const sig_grid *g, const sig_capsule *caps, size_t n_caps, uint8_t *marks, uint32_t *cells);
int32_t sig_beside(const sig_grid *g, const sig_ways *w, const uint32_t *lists, const size_t *counts, uint8_t *marks,
                   uint32_t *cells);

static inline bool before(const sig_entry *a, const sig_entry *b)
{
    if (a->f != b->f) {
        return a->f < b->f;
    }
    if (a->g != b->g) {
        return a->g < b->g;
    }
    return a->key < b->key;
}

static inline void heap_push(run_state *r, sig_entry e)
{
    sig_entry *h = r->s->heap;
    int32_t i = r->heap_len++;
    while (i > 0) {
        const int32_t up = (i - 1) / 2;
        if (!before(&e, &h[up])) {
            break;
        }
        h[i] = h[up];
        i = up;
    }
    h[i] = e;
}

/* Take the first entry off the (not empty) heap. */
static inline sig_entry heap_pop(run_state *r)
{
    sig_entry *h = r->s->heap;
    const sig_entry top = h[0];
    const int32_t len = --r->heap_len;
    const sig_entry last = h[len];
    int32_t i = 0;
    for (;;) {
        int32_t kid = 2 * i + 1;
        if (kid >= len) {
            break;
        }
        if (kid + 1 < len && before(&h[kid + 1], &h[kid])) {
            kid++;
        }
        if (!before(&h[kid], &last)) {
            break;
        }
        h[i] = h[kid];
        i = kid;
    }
    h[i] = last;
    return top;
}

/* Queue e; the caller has checked that there is room (pushed < queue_cap). */
static inline void queue_push(run_state *r, sig_entry e)
{
    const double at = e.f * BUCKETS_PER_MM;
    const int32_t bucket = !(at > 0.0) ? 0 : at < BUCKETS - 1 ? (int32_t)at : BUCKETS - 1;
    r->pushed++;
    if (bucket <= r->bucket) {
        heap_push(r, e);
        return;
    }
    e.next = r->heads[bucket];
    r->heads[bucket] = r->pooled;
    r->s->pool[r->pooled++] = e;
}

/* Make sure the heap holds the cheapest entry; return false when the queue is empty. */
static inline bool queue_ready(run_state *r)
{
    while (r->heap_len == 0) {
        if (r->bucket == BUCKETS - 1) {
            return false;
        }
        for (int32_t i = r->heads[++r->bucket]; i >= 0; i = r->s->pool[i].next) {
            const sig_entry *e = &r->s->pool[i];
            if (e->g <= r->s->nodes[e->key / 16].g) { /* else a cheaper way was found while it waited */
                heap_push(r, *e);
            }
        }
    }
    return true;
}

/* Cells from (ix, iy) to the goal box along each axis. */
static inline double gap_x(const run_state *r, int32_t ix)
{
    return ix < r->x0 ? r->x0 - ix : ix > r->x1 ? ix - r->x1 : 0;
}

static inline double gap_y(const run_state *r, int32_t iy)
{
    return iy < r->y0 ? r->y0 - iy : iy > r->y1 ? iy - r->y1 : 0;
}

/* Octile distance to the goal box, never too high; summed as Search.h does. */
static inline double octile(double dx, double dy)
{
    return (dx < dy ? dx : dy) * SQRT2 + fabs(dx - dy);
}

/* The same distance summed as Search.expand does: it may differ from octile() in the last bit. */
static inline double octile_moves(double dx, double dy)
{
    return dx < dy ? dx * SQRT2 + dy - dx : dy * SQRT2 + dx - dy;
}

/* Record a cheaper way to a state and queue it. dist: octile distance in cells from there. */
static inline void reach(run_state *r, int32_t state, double g, int32_t came, int32_t parent, double dist)
{
    sig_node *node = &r->s->nodes[state];
    const uint32_t flags = (node->tag & ~FLAGS) == r->tag ? node->tag & FLAGS : 0u;
    node->g = g;
    node->parent = parent;
    node->tag = r->tag | flags;
    queue_push(r, (sig_entry){.f = g + dist * r->s->hcell, .g = g, .key = state * 16 + came + 1});
}

static inline bool cheaper(const run_state *r, int32_t state, double g)
{
    const sig_node *node = &r->s->nodes[state];
    return (node->tag & ~FLAGS) != r->tag || g < node->g;
}

static inline bool passes(uint16_t owner, uint16_t net)
{
    return owner == 0u || owner == net;
}

/* Queue the moves on the layer and the layer change from state. The cost sums keep the Python order. */
static inline void expand(run_state *r, int32_t state, double g, int32_t came, bool tht, bool negotiated)
{
    const sig_search *s = r->s;
    const int32_t layer = state >= r->n ? 1 : 0;
    const int32_t base = layer * r->n;
    const int32_t idx = state - base;
    const int32_t iy = idx / s->nx;
    const int32_t ix = idx % s->nx;
    const uint16_t *fixed = s->fixed[layer];
    const uint16_t *occ = s->occ[layer];
    for (int32_t d = 0; d < DIRS; d++) {
        const int32_t jx = ix + DX[d];
        const int32_t jy = iy + DY[d];
        if (jx < 0 || jx >= s->nx || jy < 0 || jy >= s->ny) {
            continue;
        }
        const int32_t j = jy * s->nx + jx;
        double gj = g + s->step[layer][d];
        if (!cheaper(r, base + j, gj) || !passes(fixed[j], s->net)) {
            continue; /* no cost is below 0, so a move too dear by now stays so: most end here, no price fetched */
        }
        if (s->dear != NULL) {
            gj += (double)s->dear[j];
        }
        if (negotiated) {
            gj = gj + (double)s->hist[layer][j] + s->pres * occ[j];
        } else if (occ[j] != 0u) {
            if (s->soft < 0.0) {
                continue;
            }
            gj += s->soft;
        }
        if (came >= 0) {
            gj += s->turn[(uint32_t)(d - came) % DIRS];
        }
        if (cheaper(r, base + j, gj)) {
            const double dx = gap_x(r, jx);
            const double dy = gap_y(r, jy);
            reach(r, base + j, gj, d, state, negotiated ? octile(dx, dy) : octile_moves(dx, dy));
        }
    }

    const int32_t other = 1 - layer;
    const int32_t twin = other * r->n + idx;
    double gv = g;
    if (!tht) {
        if (!passes(s->vfixed[idx], s->net) || !passes(s->fixed[other][idx], s->net)) {
            return;
        }
        const uint16_t vocc = s->vocc[idx];
        const uint16_t tocc = s->occ[other][idx];
        if (negotiated) {
            gv = g + (s->via + (double)s->vhist[idx] + s->pres * (vocc + tocc));
        } else {
            const int32_t taken = (vocc != 0u) + (tocc != 0u);
            if (taken > 0 && s->soft < 0.0) {
                return;
            }
            gv = g + s->via + s->soft * taken;
        }
    }
    if (cheaper(r, twin, gv)) {
        reach(r, twin, gv, -1, state, octile(gap_x(r, ix), gap_y(r, iy)));
    }
}

/* Write the states from the start to state into path; return how many, or ERR_SPACE. */
static int32_t trace(const sig_search *s, int32_t state)
{
    int32_t len = 0;
    for (int32_t at = state; at >= 0; at = s->nodes[at].parent) {
        if (len == s->path_cap) {
            return ERR_SPACE;
        }
        s->path[len++] = at;
    }
    for (int32_t a = 0, b = len - 1; a < b; a++, b--) {
        const int32_t swap = s->path[a];
        s->path[a] = s->path[b];
        s->path[b] = swap;
    }
    return len;
}

static int32_t run(run_state *r, bool negotiated)
{
    const sig_search *s = r->s;
    for (int32_t expanded = 0; expanded < s->max_expand && queue_ready(r);) {
        const sig_entry e = heap_pop(r);
        const int32_t state = e.key / 16;
        const sig_node *node = &s->nodes[state];
        if (e.g > node->g) {
            continue; /* a cheaper way was found after this one was queued */
        }
        if ((node->tag & FLAG_GOAL) != 0u) {
            return trace(s, state);
        }
        if (s->queue_cap - r->pushed < DIRS + 1) {
            return ERR_SPACE;
        }
        expanded++;
        expand(r, state, e.g, e.key % 16 - 1, (node->tag & FLAG_THT) != 0u, negotiated);
    }
    return 0;
}

/* Flag a state for this search, as yet unreached. */
static void flag(const run_state *r, int32_t state, uint32_t bit)
{
    sig_node *node = &r->s->nodes[state];
    if ((node->tag & ~FLAGS) != r->tag) {
        node->g = INFINITY;
        node->tag = r->tag;
    }
    node->tag |= bit;
}

static bool all_below(const int32_t *items, int32_t count, int32_t limit)
{
    for (int32_t i = 0; i < count; i++) {
        if (items[i] < 0 || items[i] >= limit) {
            return false;
        }
    }
    return true;
}

static bool valid(const sig_search *s)
{
    if (s->nx < 1 || s->ny < 1 || (int64_t)s->nx * s->ny > MAX_STATES / LAYERS) {
        return false;
    }
    if (s->n_starts < 0 || s->n_goals < 0 || s->n_tht < 0 || s->queue_cap < 0 || s->path_cap < 0) {
        return false;
    }
    if (s->generation == 0u || s->generation >> (32u - GEN_SHIFT) != 0u) {
        return false;
    }
    const int32_t n = s->nx * s->ny;
    return all_below(s->starts, s->n_starts, LAYERS * n) && all_below(s->goals, s->n_goals, LAYERS * n) &&
           all_below(s->tht, s->n_tht, n);
}

/* Return the length of the cheapest path (now in s->path), 0 when there is none, or a negative ERR_ code. */
int32_t sig_search_run(const sig_search *s)
{
    if (!valid(s)) {
        return ERR_ARG;
    }
    if (s->queue_cap < s->n_starts) {
        return ERR_SPACE;
    }
    run_state r; /* not "= {...}": that would clear heads twice */
    r.s = s;
    r.n = s->nx * s->ny;
    r.tag = s->generation << GEN_SHIFT;
    r.x0 = r.y0 = INT32_MAX;
    r.x1 = r.y1 = -1;
    r.pushed = r.pooled = r.heap_len = 0;
    r.bucket = -1;
    for (int32_t i = 0; i < BUCKETS; i++) {
        r.heads[i] = -1;
    }
    for (int32_t i = 0; i < s->n_goals; i++) {
        const int32_t cell = s->goals[i] % r.n;
        const int32_t ix = cell % s->nx;
        const int32_t iy = cell / s->nx;
        r.x0 = ix < r.x0 ? ix : r.x0;
        r.x1 = ix > r.x1 ? ix : r.x1;
        r.y0 = iy < r.y0 ? iy : r.y0;
        r.y1 = iy > r.y1 ? iy : r.y1;
        flag(&r, s->goals[i], FLAG_GOAL);
    }
    for (int32_t i = 0; i < s->n_tht; i++) {
        flag(&r, s->tht[i], FLAG_THT);
        flag(&r, s->tht[i] + r.n, FLAG_THT);
    }
    for (int32_t i = 0; i < s->n_starts; i++) {
        const int32_t state = s->starts[i];
        const int32_t cell = state % r.n;
        if (cheaper(&r, state, 0.0)) {
            reach(&r, state, 0.0, -1, -1, octile(gap_x(&r, cell % s->nx), gap_y(&r, cell / s->nx)));
        }
    }
    return s->negotiated != 0u ? run(&r, true) : run(&r, false); /* one compiled loop for each way of pricing */
}

/*
 * Add step to counts[cell] for every cell, each listed once (count_cells in grid.py). ERR_ARG, and no change, if a
 * cell is not below n or its count would leave 0 .. 65535.
 */
int32_t sig_count(uint16_t *counts, size_t n, const uint32_t *cells, size_t n_cells, int32_t step)
{
    for (size_t i = 0; i < n_cells; i++) {
        if (cells[i] >= n) {
            return ERR_ARG;
        }
    }
    for (size_t i = 0; i < n_cells; i++) {
        const int64_t sum = (int64_t)counts[cells[i]] + step;
        if (sum < 0 || sum > UINT16_MAX) { /* take back what is done, so a cell listed twice can't wrap round */
            while (i-- > 0) {
                counts[cells[i]] = (uint16_t)(counts[cells[i]] - step);
            }
            return ERR_ARG;
        }
        counts[cells[i]] = (uint16_t)sum;
    }
    return 0;
}

/*
 * Record owner as a blocker of cells (mark_cells in grid.py): 0 becomes owner, another owner becomes MULTI. ERR_ARG,
 * and no change, if a cell is not below n.
 */
int32_t sig_mark(uint16_t *owners, size_t n, const uint32_t *cells, size_t n_cells, uint16_t owner)
{
    for (size_t i = 0; i < n_cells; i++) {
        if (cells[i] >= n) {
            return ERR_ARG;
        }
    }
    for (size_t i = 0; i < n_cells; i++) {
        uint16_t *at = &owners[cells[i]];
        *at = passes(*at, owner) ? owner : MULTI;
    }
    return 0;
}

/* Raise prices[cell] to price for every cell where it is lower. ERR_ARG, and no change, if a cell is not below n. */
int32_t sig_raise(float *prices, size_t n, const uint32_t *cells, size_t n_cells, double price)
{
    for (size_t i = 0; i < n_cells; i++) {
        if (cells[i] >= n) {
            return ERR_ARG;
        }
    }
    const float rounded = (float)price;
    for (size_t i = 0; i < n_cells; i++) {
        if (price > (double)prices[cells[i]]) {
            prices[cells[i]] = rounded;
        }
    }
    return 0;
}

/* v as an int32 within lo .. hi; lo for a NaN. */
static inline int32_t clamp(double v, int32_t lo, int32_t hi)
{
    return !(v > lo) ? lo : v > hi ? hi : (int32_t)v;
}

/* The outline of a capsule along one row (y = py): widen left .. right to hold it (Grid._capsule_rows). */
static void row_cut(const sig_capsule *c, double ox, double oy, double py, double *left, double *right)
{
    const double ends[2][2] = {{c->x1, c->y1}, {c->x2, c->y2}};
    for (int k = 0; k < 2; k++) { /* the disc at each end */
        const double dy = py - ends[k][1];
        const double h2 = c->r * c->r - dy * dy;
        if (h2 > 0.0) {
            const double h = sqrt(h2);
            *left = fmin(*left, ends[k][0] - h);
            *right = fmax(*right, ends[k][0] + h);
        }
    }
    if (c->y1 == c->y2) {
        return; /* level: the discs already give the widest cut */
    }
    for (int k = 1; k >= -1; k -= 2) { /* the two long sides */
        const double ax = c->x1 + k * ox;
        const double ay = c->y1 + k * oy;
        const double bx = c->x2 + k * ox;
        const double by = c->y2 + k * oy;
        if (fmin(ay, by) <= py && py <= fmax(ay, by)) {
            const double x = ax + (py - ay) * (bx - ax) / (by - ay);
            *left = fmin(*left, x);
            *right = fmax(*right, x);
        }
    }
}

/*
 * List in cells, each once, the cells whose centre lies inside one of the capsules; return how many. cells needs
 * room for the whole grid, and is not in order; marks (a byte per cell) must be all 0 and is so again afterwards. ERR_ARG: a bad grid.
 */
int32_t sig_cover(const sig_grid *g, const sig_capsule *caps, size_t n_caps, uint8_t *marks, uint32_t *cells)
{
    if (g->nx < 1 || g->ny < 1 || (int64_t)g->nx * g->ny > INT32_MAX || !(g->cell > 0.0)) {
        return ERR_ARG;
    }
    int32_t found = 0;
    for (const sig_capsule *c = caps; c < caps + n_caps; c++) {
        if (!(c->r > 0.0)) {
            continue;
        }
        const double dx = c->x2 - c->x1;
        const double dy = c->y2 - c->y1;
        const double length = sqrt(dx * dx + dy * dy);
        const double ox = length > 0.0 ? (c->y1 - c->y2) / length * c->r : 0.0;
        const double oy = length > 0.0 ? dx / length * c->r : 0.0;
        const double low = fmin(c->y1, c->y2) - c->r;
        const double high = fmax(c->y1, c->y2) + c->r;
        const int32_t last = clamp(ceil((high - g->y0) / g->cell), -1, g->ny - 1);
        for (int32_t iy = clamp(floor((low - g->y0) / g->cell - 0.5), 0, g->ny); iy <= last; iy++) {
            double left = INFINITY;
            double right = -INFINITY;
            row_cut(c, ox, oy, g->y0 + (iy + 0.5) * g->cell, &left, &right);
            if (!(right > left)) {
                continue;
            }
            /* 1e-9 cells: rounding must not decide whether a centre on the limit is in (Grid._span) */
            const int32_t i0 = clamp(floor((left - g->x0) / g->cell - 0.5 + 1e-9) + 1.0, 0, g->nx);
            const int32_t i1 = clamp(ceil((right - g->x0) / g->cell - 0.5 - 1e-9), 0, g->nx);
            for (int32_t cell = iy * g->nx + i0; cell < iy * g->nx + i1; cell++) {
                if (marks[cell] == 0u) {
                    marks[cell] = 1u;
                    cells[found++] = (uint32_t)cell;
                }
            }
        }
    }
    for (int32_t i = 0; i < found; i++) {
        marks[cells[i]] = 0u;
    }
    return found;
}

typedef struct {
    double x, y;
} point;

static inline double apart(point a, point b)
{
    const double dx = a.x - b.x;
    const double dy = a.y - b.y;
    return sqrt(dx * dx + dy * dy);
}

/* The point of the straight piece a - b nearest to p (slots.nearest). */
static inline point nearest(point a, point b, point p)
{
    const double dx = b.x - a.x;
    const double dy = b.y - a.y;
    const double square = dx * dx + dy * dy;
    double t = square != 0.0 ? ((p.x - a.x) * dx + (p.y - a.y) * dy) / square : 0.0;
    t = t < 1.0 ? t : 1.0;
    t = t > 0.0 ? t : 0.0;
    return (point){a.x + t * dx, a.y + t * dy};
}

/* Twice the area of the triangle a, b, p: more than 0 on one side of the line a - b, less on the other. */
static inline double turn_of(point a, point b, point p)
{
    return (b.x - a.x) * (p.y - a.y) - (b.y - a.y) * (p.x - a.x);
}

/* Row i of a table of that many numbers per row. */
static inline const double *row_of(const double *table, int32_t i, size_t width)
{
    return &table[(size_t)i * width];
}

static inline point corner(const sig_ways *w, int32_t i)
{
    const double *at = row_of(w->corners, i, 2);
    return (point){at[0], at[1]};
}

/* Is p in cut-out k (even-odd rule)? A point on a side isn't: a way may run along it (_Slot.holds). */
static bool holds(const sig_ways *w, int32_t k, point p)
{
    const double *box = row_of(w->boxes, k, 4);
    if (!(box[0] < p.x && p.x < box[2] && box[1] < p.y && p.y < box[3])) {
        return false;
    }
    bool inside = false;
    const int32_t end = w->first[k + 1];
    point b = corner(w, w->first[k]);
    for (int32_t i = w->first[k]; i < end; i++) {
        const point a = b;
        b = corner(w, i + 1 < end ? i + 1 : w->first[k]);
        if (apart(p, nearest(a, b, p)) < w->on_side) {
            return false;
        }
        if ((a.y > p.y) != (b.y > p.y) && p.x < a.x + (p.y - a.y) * (b.x - a.x) / (b.y - a.y)) {
            inside = !inside;
        }
    }
    return inside;
}

/* Does the straight line p - q go through cut-out k (_Slot.stops)? */
static bool stops(const sig_ways *w, int32_t k, point p, point q)
{
    const double *box = row_of(w->boxes, k, 4);
    if (fmax(p.x, q.x) <= box[0] || fmin(p.x, q.x) >= box[2] || fmax(p.y, q.y) <= box[1] || fmin(p.y, q.y) >= box[3]) {
        return false;
    }
    const int32_t begin = w->first[k];
    const int32_t end = w->first[k + 1];
    bool left = false;
    bool right = false;
    for (int32_t i = begin; i < end && !(left && right); i++) {
        const double turn = turn_of(p, q, corner(w, i));
        left = left || turn > w->graze;
        right = right || turn < -w->graze;
    }
    if (!left || !right) {
        return false; /* the whole slot lies on one side of the line */
    }
    point b = corner(w, end - 1);
    double tb = turn_of(p, q, b);
    for (int32_t i = begin; i < end; i++) { /* the sides in another order than in Python: any one decides */
        const point a = b;
        const double ta = tb;
        b = corner(w, i);
        tb = turn_of(p, q, b);
        if ((ta > w->graze && tb < -w->graze) || (ta < -w->graze && tb > w->graze)) {
            const double tp = turn_of(a, b, p);
            const double tq = turn_of(a, b, q);
            if ((tp > w->graze && tq < -w->graze) || (tp < -w->graze && tq > w->graze)) {
                return true;
            }
        }
    }
    /* corner to corner through the inside crosses no side: its middle tells */
    return holds(w, k, (point){(p.x + q.x) / 2.0, (p.y + q.y) / 2.0});
}

static bool sees(const sig_ways *w, point p, point q)
{
    for (int32_t k = 0; k < w->n_slots; k++) {
        if (stops(w, k, p, q)) {
            return false;
        }
    }
    return true;
}

/* Is a way from the copper to p shorter than reach (Ways.closer)? */
static bool closer(const sig_ways *w, point p, double reach)
{
    for (int32_t i = 0; i < w->n_core; i++) {
        const double *e = row_of(w->core, i, 4);
        const point at = nearest((point){e[0], e[1]}, (point){e[2], e[3]}, p);
        if (apart(p, at) < reach && sees(w, p, at)) {
            return true;
        }
    }
    for (int32_t i = 0; i < w->n_bends; i++) {
        const double *bend = row_of(w->bends, i, 3);
        if (bend[0] >= reach) {
            break; /* nearest first */
        }
        const point at = {bend[1], bend[2]};
        if (bend[0] + apart(p, at) < reach && sees(w, p, at)) {
            return true;
        }
    }
    return false;
}

/* Is no part of a cut-out within reach of p (Slots.clear)? */
static bool clear_of_slots(const sig_ways *w, point p, double reach)
{
    for (int32_t k = 0; k < w->n_slots; k++) {
        const double *box = row_of(w->boxes, k, 4);
        if (!(box[0] < p.x + reach && box[2] > p.x - reach && box[1] < p.y + reach && box[3] > p.y - reach)) {
            continue;
        }
        if (holds(w, k, p)) {
            return false;
        }
        point b = corner(w, w->first[k + 1] - 1);
        for (int32_t i = w->first[k]; i < w->first[k + 1]; i++) {
            const point a = b;
            b = corner(w, i);
            if (apart(p, nearest(a, b, p)) <= reach) {
                return false;
            }
        }
    }
    return true;
}

static inline point centre(const sig_grid *g, uint32_t cell)
{
    const int32_t ix = (int32_t)cell % g->nx;
    const int32_t iy = (int32_t)cell / g->nx;
    return (point){g->x0 + (ix + 0.5) * g->cell, g->y0 + (iy + 0.5) * g->cell};
}

/* Where to halve a block of cells: at this x or y. */
typedef struct {
    double middle;
    bool by_x;
} halving;

/* Judge one block of cells: 1 all are closer than w->reach, 0 none is, -1 halve it as split tells. */
static int32_t judge(const sig_grid *g, const sig_ways *w, const uint32_t *cells, int32_t len, halving *split)
{
    point low = centre(g, cells[0]);
    if (len == 1) {
        return closer(w, low, w->reach) ? 1 : 0;
    }
    point high = low;
    for (int32_t i = 1; i < len; i++) {
        const point p = centre(g, cells[i]);
        low = (point){fmin(low.x, p.x), fmin(low.y, p.y)};
        high = (point){fmax(high.x, p.x), fmax(high.y, p.y)};
    }
    const point middle = {(low.x + high.x) / 2.0, (low.y + high.y) / 2.0};
    const double off = apart(low, middle) + w->graze;
    if (off <= w->block && clear_of_slots(w, middle, off)) {
        if (closer(w, middle, w->reach - off)) {
            return 1;
        }
        if (!closer(w, middle, w->reach + off)) {
            return 0;
        }
    }
    split->by_x = high.x - low.x >= high.y - low.y;
    split->middle = split->by_x ? middle.x : middle.y;
    return -1;
}

/* Move those of cells that are closer than w->reach to the front; return how many (Ways.within). Order is lost. */
static int32_t within(const sig_grid *g, const sig_ways *w, uint32_t *cells, int32_t len)
{
    enum { DEPTH = 128 }; /* a block is halved at most about 31 times each way; one waits per halving */
    struct {
        int32_t from, to;
    } todo[DEPTH] = {{0, len}};
    int32_t waiting = len > 0 ? 1 : 0;
    int32_t kept = 0;
    while (waiting > 0) { /* always the block that starts first: what lies before it is settled */
        const int32_t from = todo[waiting - 1].from;
        const int32_t to = todo[waiting - 1].to;
        halving split = {0.0, false};
        const int32_t all = judge(g, w, &cells[from], to - from, &split);
        waiting--;
        if (all > 0) {
            for (int32_t i = from; i < to; i++) {
                cells[kept++] = cells[i];
            }
        }
        if (all >= 0) {
            continue;
        }
        int32_t cut = from;
        for (int32_t i = from; i < to; i++) {
            const point p = centre(g, cells[i]);
            if ((split.by_x ? p.x : p.y) <= split.middle) {
                const uint32_t swap = cells[i];
                cells[i] = cells[cut];
                cells[cut++] = swap;
            }
        }
        if (cut == from || cut == to || waiting + 2 > DEPTH) {
            return ERR_SPACE; /* can't be: the cells are different ones */
        }
        todo[waiting].from = cut;
        todo[waiting++].to = to;
        todo[waiting].from = from;
        todo[waiting++].to = cut;
    }
    return kept;
}

/*
 * List in cells, each once and in no order that means anything, the cells a piece of copper beside a slot keeps others
 * off; return how many. lists holds three lists one after the other, of counts[0..2] cells: those the air gap alone
 * closes, those too near by the straight line, and all that can matter. A cell of the third is kept if it is in the
 * first; else, in a shadow, if the way to it is shorter than reach; else if it is in the second. cells needs room for
 * the whole grid; marks (a byte per cell) must be all 0 and is so again afterwards. ERR_ARG: a bad grid or cell.
 */
int32_t sig_beside(const sig_grid *g, const sig_ways *w, const uint32_t *lists, const size_t *counts, uint8_t *marks,
                   uint32_t *cells)
{
    const unsigned AIR = 1u;
    const unsigned STRAIGHT = 2u;
    const unsigned SEEN = 4u;
    if (g->nx < 1 || g->ny < 1 || (int64_t)g->nx * g->ny > INT32_MAX) {
        return ERR_ARG;
    }
    const int32_t n = g->nx * g->ny;
    const size_t total = counts[0] + counts[1] + counts[2];
    for (size_t i = 0; i < total; i++) {
        if (lists[i] >= (uint32_t)n) {
            return ERR_ARG;
        }
    }
    for (size_t i = 0; i < counts[0] + counts[1]; i++) {
        marks[lists[i]] |= (uint8_t)(i < counts[0] ? AIR : STRAIGHT);
    }
    int32_t kept = 0;
    int32_t ask = n; /* the cells to measure gather at the end of the buffer: every cell is in one place only */
    for (size_t i = counts[0] + counts[1]; i < total; i++) {
        const uint32_t cell = lists[i];
        const unsigned mark = marks[cell];
        if ((mark & SEEN) != 0u) {
            continue;
        }
        marks[cell] = (uint8_t)(mark | SEEN);
        if ((mark & AIR) != 0u) {
            cells[kept++] = cell;
            continue;
        }
        const point p = centre(g, cell);
        bool shaded = false;
        for (const double *box = w->shadows; !shaded && box < row_of(w->shadows, w->n_shadows, 4); box += 4) {
            shaded = box[0] < p.x && p.x < box[2] && box[1] < p.y && p.y < box[3];
        }
        if (shaded) {
            cells[--ask] = cell;
        } else if ((mark & STRAIGHT) != 0u) {
            cells[kept++] = cell;
        }
    }
    for (size_t i = 0; i < total; i++) {
        marks[lists[i]] = 0u;
    }
    const int32_t near = within(g, w, &cells[ask], n - ask);
    if (near < 0) {
        return near;
    }
    for (int32_t i = 0; i < near; i++) {
        cells[kept++] = cells[ask + i];
    }
    return kept;
}
