#ifndef PCB_ASTAR_ROUTER_HPP
#define PCB_ASTAR_ROUTER_HPP

#include <vector>
#include "router_interface.hpp"

class AStarRouter final : public IRouter {
public:
    AStarRouter() = default;
    ~AStarRouter() override = default;

    std::vector<Point3D> route_two_pin(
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
        int net_id) const override;

    void rasterize_line(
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
        int val) const override;

    void manage_grid(
        std::vector<int>& grid,
        int cols,
        int rows,
        double min_x,
        double min_y,
        double res,
        const std::vector<Segment3D>& segs,
        int net_id,
        bool add) const override;
};

#endif // PCB_ASTAR_ROUTER_HPP
