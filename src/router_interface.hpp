#ifndef PCB_ROUTER_INTERFACE_HPP
#define PCB_ROUTER_INTERFACE_HPP

#include <vector>
#include "types.hpp"

struct RouterConfig {
    int num_layers = 2;
    double grid_res = 1.0;
    double via_penalty = 25.0;
    double wire_comp_overlap_penalty = 1000.0;
    double cross_penalty = 500.0;
    double non_pref_dir_factor = 0.25;
    double diag_extra_factor = 0.15;
    double bend_penalty_factor = 0.8;
    double pin_escape_margin = 2.0;
    double clearance_penalty = 4.0;
};

class IRouter {
public:
    virtual ~IRouter() = default;

    // Must be thread-safe for concurrent OpenMP invocations on a shared const instance.
    virtual std::vector<Point3D> route_two_pin(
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
        int net_id) const = 0;

    virtual void rasterize_line(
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
        int val) const = 0;

    virtual void manage_grid(
        std::vector<int>& grid,
        int cols,
        int rows,
        double min_x,
        double min_y,
        double res,
        const std::vector<Segment3D>& segs,
        int net_id,
        bool add) const = 0;
};

#endif // PCB_ROUTER_INTERFACE_HPP
