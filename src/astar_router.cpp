#include "astar_router.hpp"

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <functional>
#include <limits>
#include <vector>

namespace {

struct AStarNode {
    int c, r, l;
    double g;
    double f;
    bool operator>(const AStarNode& o) const { return f > o.f; }
};

struct ReusableMinHeap {
    std::vector<AStarNode> buf;
    std::greater<AStarNode> cmp;

    void clear() { buf.clear(); }
    bool empty() const { return buf.empty(); }
    const AStarNode& top() const { return buf.front(); }

    void push(const AStarNode& node) {
        buf.push_back(node);
        std::push_heap(buf.begin(), buf.end(), cmp);
    }

    void pop() {
        std::pop_heap(buf.begin(), buf.end(), cmp);
        buf.pop_back();
    }
};

struct AStarWorkspace {
    std::vector<double> g_score;
    std::vector<int> came_from;
    std::vector<uint32_t> visited_stamp;
    uint32_t current_stamp = 0;
    ReusableMinHeap pq;
};

} // namespace

std::vector<Point3D> AStarRouter::route_two_pin(
    const Point3D& start,
    const Point3D& goal,
    const std::vector<AABB>& comp_boxes,
    const std::vector<int>& occupancy_grid,
    const std::vector<double>& history_cost,
    int cols,
    int rows,
    double min_x,
    double min_y,
    const RouterConfig& config,
    int net_id) const
{
    if (config.grid_res <= 0.0 || cols <= 0 || rows <= 0 || config.num_layers <= 0) {
        return { start, { start.x + 20000, start.y + 20000, start.l }, goal };
    }

    const int start_c = static_cast<int>(std::round((start.x - min_x) / config.grid_res));
    const int start_r = static_cast<int>(std::round((start.y - min_y) / config.grid_res));
    const int goal_c  = static_cast<int>(std::round((goal.x  - min_x) / config.grid_res));
    const int goal_r  = static_cast<int>(std::round((goal.y  - min_y) / config.grid_res));
    const int n_layers = config.num_layers;
    const size_t total_cells = static_cast<size_t>(cols) * static_cast<size_t>(rows) * static_cast<size_t>(n_layers);

    if (start_c < 0 || start_c >= cols || start_r < 0 || start_r >= rows ||
        goal_c < 0 || goal_c >= cols || goal_r < 0 || goal_r >= rows ||
        start.l < 0 || start.l >= n_layers || goal.l < 0 || goal.l >= n_layers ||
        occupancy_grid.size() < total_cells || history_cost.size() < total_cells) {
        return { start, { start.x + 20000, start.y + 20000, start.l }, goal };
    }

    thread_local AStarWorkspace ws;
    if (ws.visited_stamp.size() < total_cells) {
        ws.g_score.resize(total_cells);
        ws.came_from.resize(total_cells);
        ws.visited_stamp.resize(total_cells, 0u);
    }
    if (ws.current_stamp == std::numeric_limits<uint32_t>::max()) {
        std::fill(ws.visited_stamp.begin(), ws.visited_stamp.end(), 0u);
        ws.current_stamp = 0u;
    }
    const uint32_t stamp = ++ws.current_stamp;
    ws.pq.clear();

    const int layer_stride = cols * rows;
    auto get_idx = [&](int c, int r, int l) { return l * layer_stride + r * cols + c; };

    const int start_idx = get_idx(start_c, start_r, start.l);
    const int goal_idx  = get_idx(goal_c, goal_r, goal.l);
    ws.visited_stamp[start_idx] = stamp;
    ws.g_score[start_idx] = 0.0;
    ws.came_from[start_idx] = -1;
    ws.pq.push({ start_c, start_r, start.l, 0.0, 0.0 });

    const int dc[8] = { 1, -1, 0, 0, 1, 1, -1, -1 };
    const int dr[8] = { 0, 0, 1, -1, 1, -1, 1, -1 };
    bool found = false;
    int iters = 0;
    const double dist_grid = (std::abs(goal.x - start.x) + std::abs(goal.y - start.y)) / config.grid_res;
    const int max_iters = std::min(50000, static_cast<int>(5000 + dist_grid * 60));

    while (!ws.pq.empty() && iters < max_iters) {
        auto curr = ws.pq.top();
        ws.pq.pop();
        const int curr_idx = get_idx(curr.c, curr.r, curr.l);
        if (curr.g > ws.g_score[curr_idx]) continue;
        iters++;
        if (curr.c == goal_c && curr.r == goal_r && curr.l == goal.l) {
            found = true;
            break;
        }

        bool has_prev_planar = false;
        int prev_dc = 0, prev_dr = 0;
        const int parent_idx = ws.came_from[curr_idx];
        if (parent_idx != -1) {
            const int prev_l = parent_idx / layer_stride;
            if (prev_l == curr.l) {
                const int prev_rem = parent_idx % layer_stride;
                const int prev_r = prev_rem / cols;
                const int prev_c = prev_rem % cols;
                prev_dc = curr.c - prev_c;
                prev_dr = curr.r - prev_r;
                has_prev_planar = true;
            }
        }

        const double curr_g = ws.g_score[curr_idx];

        for (int d = 0; d < 8; ++d) {
            int nc = curr.c + dc[d], nr = curr.r + dr[d], nl = curr.l;
            if (nc < 0 || nc >= cols || nr < 0 || nr >= rows) continue;
            double step_cost = (d < 4) ? config.grid_res : 1.41421356 * config.grid_res;
            if (d < 4) {
                if ((nl % 2 == 0) && dc[d] == 0) step_cost += config.grid_res * config.non_pref_dir_factor;
                if ((nl % 2 == 1) && dr[d] == 0) step_cost += config.grid_res * config.non_pref_dir_factor;
            } else {
                step_cost += config.grid_res * config.diag_extra_factor;
            }

            if (has_prev_planar && (dc[d] != prev_dc || dr[d] != prev_dr)) {
                step_cost += config.bend_penalty_factor * config.grid_res;
            }

            double nx = min_x + nc * config.grid_res, ny = min_y + nr * config.grid_res;
            if (nl == 0 &&
                std::abs(nx - start.x) + std::abs(ny - start.y) > config.pin_escape_margin &&
                std::abs(nx - goal.x) + std::abs(ny - goal.y) > config.pin_escape_margin) {
                for (const auto& box : comp_boxes) {
                    if (nx >= box.xmin && nx <= box.xmax && ny >= box.ymin && ny <= box.ymax) {
                        step_cost += config.wire_comp_overlap_penalty;
                        break;
                    }
                }
            }

            const int row_base = nl * layer_stride + nr * cols;
            const int n_idx = row_base + nc;
            int occ = occupancy_grid[n_idx];
            if (occ != -1 && occ != net_id) step_cost += config.cross_penalty;

            if (config.clearance_penalty > 0.0) {
                bool near_other = false;
                if (nc > 0) {
                    int o = occupancy_grid[row_base + (nc - 1)];
                    if (o != -1 && o != net_id) near_other = true;
                }
                if (!near_other && nc + 1 < cols) {
                    int o = occupancy_grid[row_base + (nc + 1)];
                    if (o != -1 && o != net_id) near_other = true;
                }
                if (!near_other && nr > 0) {
                    int o = occupancy_grid[row_base - cols + nc];
                    if (o != -1 && o != net_id) near_other = true;
                }
                if (!near_other && nr + 1 < rows) {
                    int o = occupancy_grid[row_base + cols + nc];
                    if (o != -1 && o != net_id) near_other = true;
                }
                if (near_other) {
                    step_cost += config.clearance_penalty;
                }
            }

            step_cost += history_cost[n_idx];

            double tentative_g = curr_g + step_cost;
            if (ws.visited_stamp[n_idx] != stamp || tentative_g < ws.g_score[n_idx]) {
                ws.visited_stamp[n_idx] = stamp;
                ws.came_from[n_idx] = curr_idx;
                ws.g_score[n_idx] = tentative_g;
                double dx = std::abs(nx - goal.x), dy = std::abs(ny - goal.y);
                double h = (dx + dy + (1.414 - 2.0) * std::min(dx, dy)) * 1.5 + std::abs(nl - goal.l) * config.via_penalty;
                ws.pq.push({ nc, nr, nl, tentative_g, tentative_g + h });
            }
        }

        if (n_layers > 1) {
            const int nc = curr.c, nr = curr.r;
            const double nx = min_x + nc * config.grid_res, ny = min_y + nr * config.grid_res;
            bool via_hits_comp = false;
            if (std::abs(nx - start.x) + std::abs(ny - start.y) > config.pin_escape_margin &&
                std::abs(nx - goal.x) + std::abs(ny - goal.y) > config.pin_escape_margin) {
                for (const auto& box : comp_boxes) {
                    if (nx >= box.xmin && nx <= box.xmax && ny >= box.ymin && ny <= box.ymax) {
                        via_hits_comp = true;
                        break;
                    }
                }
            }

            for (int delta_l = -1; delta_l <= 1; delta_l += 2) {
                int nl = curr.l + delta_l;
                if (nl < 0 || nl >= n_layers) continue;
                double step_cost = config.via_penalty;
                if (via_hits_comp) {
                    step_cost += config.wire_comp_overlap_penalty;
                }

                int n_idx = get_idx(nc, nr, nl);
                int occ = occupancy_grid[n_idx];
                if (occ != -1 && occ != net_id) step_cost += config.cross_penalty;
                step_cost += history_cost[n_idx];

                double tentative_g = curr_g + step_cost;
                if (ws.visited_stamp[n_idx] != stamp || tentative_g < ws.g_score[n_idx]) {
                    ws.visited_stamp[n_idx] = stamp;
                    ws.came_from[n_idx] = curr_idx;
                    ws.g_score[n_idx] = tentative_g;
                    double dx = std::abs(nx - goal.x), dy = std::abs(ny - goal.y);
                    double h = (dx + dy + (1.414 - 2.0) * std::min(dx, dy)) * 1.5 + std::abs(nl - goal.l) * config.via_penalty;
                    ws.pq.push({ nc, nr, nl, tentative_g, tentative_g + h });
                }
            }
        }
    }

    if (!found && (ws.visited_stamp[goal_idx] != stamp || ws.came_from[goal_idx] == -1)) {
        return { start, { start.x + 20000, start.y + 20000, start.l }, goal };
    }

    std::vector<Point3D> raw_path;
    int curr_idx = goal_idx;
    while (curr_idx != -1) {
        int l = curr_idx / layer_stride;
        int rem = curr_idx % layer_stride;
        int r = rem / cols;
        int c = rem % cols;
        raw_path.push_back({ min_x + c * config.grid_res, min_y + r * config.grid_res, l });
        curr_idx = ws.came_from[curr_idx];
    }
    std::reverse(raw_path.begin(), raw_path.end());
    raw_path[0] = start;
    raw_path.back() = goal;

    if (raw_path.size() <= 2) {
        return raw_path;
    }

    std::vector<Point3D> path;
    path.reserve(raw_path.size());
    path.push_back(raw_path[0]);
    for (size_t i = 1; i + 1 < raw_path.size(); ++i) {
        const Point3D& prev = path.back();
        const Point3D& curr = raw_path[i];
        const Point3D& next = raw_path[i + 1];
        if (prev.l == curr.l && curr.l == next.l) {
            const double dx1 = curr.x - prev.x;
            const double dy1 = curr.y - prev.y;
            const double dx2 = next.x - curr.x;
            const double dy2 = next.y - curr.y;
            const double cross = dx1 * dy2 - dy1 * dx2;
            const double dot = dx1 * dx2 + dy1 * dy2;
            const double scale = (std::abs(dx1) + std::abs(dy1)) * (std::abs(dx2) + std::abs(dy2));
            if (std::abs(cross) <= 1e-9 * scale && dot >= 0.0) {
                continue;
            }
        }
        path.push_back(curr);
    }
    path.push_back(raw_path.back());
    return path;
}

void AStarRouter::rasterize_line(
    std::vector<int>& grid,
    int cols,
    int rows,
    double min_x,
    double min_y,
    double res,
    double x0,
    double y0,
    double x1,
    double y1,
    int layer,
    int val) const
{
    if (cols <= 0 || rows <= 0 || res <= 0.0) return;
    const int n_layers = static_cast<int>(grid.size()) / (cols * rows);
    if (layer < 0 || layer >= n_layers) return;

    int c0 = static_cast<int>(std::round((x0 - min_x) / res));
    int r0 = static_cast<int>(std::round((y0 - min_y) / res));
    int c1 = static_cast<int>(std::round((x1 - min_x) / res));
    int r1 = static_cast<int>(std::round((y1 - min_y) / res));
    int dc = std::abs(c1 - c0), dr = -std::abs(r1 - r0);
    int sc = c0 < c1 ? 1 : -1, sr = r0 < r1 ? 1 : -1;
    int err = dc + dr;
    while (true) {
        if (c0 >= 0 && c0 < cols && r0 >= 0 && r0 < rows)
            grid[layer * (cols * rows) + r0 * cols + c0] = val;
        if (c0 == c1 && r0 == r1) break;
        int e2 = 2 * err;
        if (e2 >= dr) { err += dr; c0 += sc; }
        if (e2 <= dc) { err += dc; r0 += sr; }
    }
}

void AStarRouter::manage_grid(
    std::vector<int>& grid,
    int cols,
    int rows,
    double min_x,
    double min_y,
    double res,
    const std::vector<Segment3D>& segs,
    int net_id,
    bool add) const
{
    int val = add ? net_id : -1;
    for (const auto& seg : segs) {
        if (seg.p1.l == seg.p2.l) {
            rasterize_line(grid, cols, rows, min_x, min_y, res,
                           seg.p1.x, seg.p1.y, seg.p2.x, seg.p2.y, seg.p1.l, val);
        } else {
            int c = static_cast<int>(std::round((seg.p1.x - min_x) / res));
            int r = static_cast<int>(std::round((seg.p1.y - min_y) / res));
            if (c >= 0 && c < cols && r >= 0 && r < rows) {
                int l_min = std::min(seg.p1.l, seg.p2.l);
                int l_max = std::max(seg.p1.l, seg.p2.l);
                int n_layers = (cols > 0 && rows > 0) ? static_cast<int>(grid.size()) / (cols * rows) : 0;
                for (int l = l_min; l <= l_max; ++l) {
                    if (l >= 0 && l < n_layers) {
                        grid[l * (cols * rows) + r * cols + c] = val;
                    }
                }
            }
        }
    }
}
