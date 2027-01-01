/* The distance from a place to an area, and whether a line comes upon its edge: the hot loops of own_areas.py.
 *
 * An area is given as the corners of all its rings one after another: at[] holds x, y of each in whole nanometres,
 * ends[] how many corners there are up to the end of each ring, piece[] the number of the piece each ring belongs to
 * (an outline and its holes, together). No coordinate is beyond 1e9 either way (FAR in own_areas.py, which checks it):
 * a product of two differences is at most 4e18, so the difference of two products fits in 64 bits.
 *
 * Each function has a twin in own_areas.py that must give the same answer to the last bit. Nothing is allocated or kept.
 */
#include <math.h>
#include <stddef.h>
#include <stdint.h>

double area_away(const int64_t *at, const int64_t *ends, const int64_t *piece, size_t rings, int64_t x, int64_t y);
int32_t area_crossed(const int64_t *at, const int64_t *ends, size_t rings, int64_t x1, int64_t y1, int64_t x2,
                     int64_t y2);

/* The squared distance from (px, py) to the line from (0, 0) to (dx, dy). */
static double squared(double dx, double dy, double px, double py)
{
    const double length = dx * dx + dy * dy;
    double along = length > 0.0 ? (px * dx + py * dy) / length : 0.0;
    along = along < 0.0 ? 0.0 : along;
    along = along > 1.0 ? 1.0 : along;
    const double ex = px - along * dx;
    const double ey = py - along * dy;
    return ex * ex + ey * ey;
}

/* How far (x, y) is from the nearest piece, 0 inside one (even-odd within a piece); infinite for nothing. */
double area_away(const int64_t *at, const int64_t *ends, const int64_t *piece, size_t rings, int64_t x, int64_t y)
{
    double best = INFINITY;
    int inside = 0;
    int64_t first = 0;
    for (size_t r = 0; r < rings; r++) {
        if (r > 0 && piece[r] != piece[r - 1]) {
            if (inside) {
                return 0.0;
            }
        }
        const int64_t end = ends[r];
        for (int64_t i = first, before = end - 1; i < end; before = i++) {
            const int64_t ax = at[2 * before];
            const int64_t ay = at[2 * before + 1];
            const int64_t dx = at[2 * i] - ax;
            const int64_t dy = at[2 * i + 1] - ay;
            if ((ay > y) != (ay + dy > y) && ((x - ax) * dy < dx * (y - ay)) == (dy > 0)) {
                inside = !inside;
            }
            const double off = squared((double)dx, (double)dy, (double)(x - ax), (double)(y - ay));
            best = off < best ? off : best;
        }
        first = end;
    }
    return inside ? 0.0 : sqrt(best);
}

/* Which way c lies of the line from a to b: 1, -1, or 0 on it. */
static int turn(int64_t ax, int64_t ay, int64_t bx, int64_t by, int64_t cx, int64_t cy)
{
    const int64_t way = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax);
    return (way > 0) - (way < 0);
}

/* 1 if two stretches of one axis have a point in common. */
static int meet(int64_t a, int64_t b, int64_t c, int64_t d)
{
    return (a > b ? a : b) >= (c < d ? c : d) && (c > d ? c : d) >= (a < b ? a : b);
}

/* 1 if the line from (x1, y1) to (x2, y2) has a point in common with any edge. */
int32_t area_crossed(const int64_t *at, const int64_t *ends, size_t rings, int64_t x1, int64_t y1, int64_t x2,
                     int64_t y2)
{
    int64_t first = 0;
    for (size_t r = 0; r < rings; r++) {
        const int64_t end = ends[r];
        for (int64_t i = first, before = end - 1; i < end; before = i++) {
            const int64_t ax = at[2 * before];
            const int64_t ay = at[2 * before + 1];
            const int64_t bx = at[2 * i];
            const int64_t by = at[2 * i + 1];
            if (meet(ax, bx, x1, x2) && meet(ay, by, y1, y2)
                && turn(x1, y1, x2, y2, ax, ay) * turn(x1, y1, x2, y2, bx, by) <= 0
                && turn(ax, ay, bx, by, x1, y1) * turn(ax, ay, bx, by, x2, y2) <= 0) {
                return 1;
            }
        }
        first = end;
    }
    return 0;
}
