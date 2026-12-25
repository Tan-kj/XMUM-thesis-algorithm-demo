#ifndef PCB_TYPES_HPP
#define PCB_TYPES_HPP

#include <string>
#include <vector>

struct Point2D {
    double x, y;
};

struct Point3D {
    double x, y;
    int l;
};

struct Segment3D {
    Point3D p1, p2;
};

struct AABB {
    double xmin, ymin, xmax, ymax;
};

struct PinDef {
    std::string name;
    double dx, dy;
};

struct ComponentDef {
    std::string id;
    double width, height;
    double min_x, max_x, min_y, max_y;
    std::vector<PinDef> pins;
    bool is_fixed = false;
    double fixed_x = 0.0;
    double fixed_y = 0.0;
    int fixed_angle = 0;
};

struct NetConnection {
    int comp_idx;
    std::string pin_name;
};

struct NetDef {
    std::string net_id;
    std::vector<NetConnection> connections;
};

struct CompGene {
    double x, y;
    int angle;
};

#endif // PCB_TYPES_HPP
