// Real lanelet2 C++ load verification of Argus-exported OSM (Autoware-style projector).
// Build (WSL, ROS jazzy sourced):
//   g++ -std=c++17 -O1 -I/opt/ros/jazzy/include lanelet2_load_check.cpp -o /tmp/lanelet2_load_check \
//       -L/opt/ros/jazzy/lib -llanelet2_core -llanelet2_io -llanelet2_projection -Wl,-rpath,/opt/ros/jazzy/lib
// Usage: /tmp/lanelet2_load_check <osm> <lat> <lon> <alt>   -> JSON on stdout
#include <lanelet2_core/LaneletMap.h>
#include <lanelet2_io/Io.h>
#include <lanelet2_projection/UTM.h>
#include <cmath>
#include <iomanip>
#include <iostream>
#include <string>

using namespace lanelet;

static std::string attr(const AttributeMap& a, const std::string& k) {
  auto it = a.find(k);
  return it == a.end() ? std::string() : it->second.value();
}
static std::string esc(const std::string& s) { return s; }  // values are plain tokens

int main(int argc, char** argv) {
  if (argc < 5) { std::cerr << "usage: osm lat lon alt\n"; return 2; }
  double lat = std::stod(argv[2]), lon = std::stod(argv[3]), alt = std::stod(argv[4]);
  projection::UtmProjector projector(Origin(GPSPoint{lat, lon, alt}), true, false);
  ErrorMessages errs;
  auto map = load(argv[1], projector, &errs);
  if (!map) {
    std::cerr << "LOAD FAILED\n";
    for (const auto& e : errs) std::cerr << e << "\n";
    return 1;
  }
  std::cout << std::setprecision(10) << std::boolalpha;
  std::cout << "{\"counts\":{\"lanelet\":" << map->laneletLayer.size()
            << ",\"area\":" << map->areaLayer.size()
            << ",\"linestring\":" << map->lineStringLayer.size()
            << ",\"point\":" << map->pointLayer.size() << "},\"lanelets\":[";
  bool first = true;
  for (const auto& ll : map->laneletLayer) {
    if (!first) std::cout << ",";
    first = false;
    const auto& a = ll.attributes();
    std::cout << "{\"id\":" << ll.id() << ",\"subtype\":\"" << esc(attr(a, "subtype"))
              << "\",\"location\":\"" << esc(attr(a, "location"))
              << "\",\"one_way\":\"" << esc(attr(a, "one_way"))
              << "\",\"speed_limit\":\"" << esc(attr(a, "speed_limit"))
              << "\",\"turn_direction\":\"" << esc(attr(a, "turn_direction"))
              << "\",\"left_len\":" << ll.leftBound().size()
              << ",\"right_len\":" << ll.rightBound().size()
              << ",\"centerline_local\":[";
    bool f2 = true;
    for (const auto& p : ll.centerline()) {
      if (!f2) std::cout << ",";
      f2 = false;
      std::cout << "[" << p.x() << "," << p.y() << "," << p.z() << "]";
    }
    std::cout << "],\"left_local\":[";
    f2 = true;
    for (const auto& p : ll.leftBound()) {
      if (!f2) std::cout << ",";
      f2 = false;
      std::cout << "[" << p.x() << "," << p.y() << "," << p.z() << "]";
    }
    std::cout << "],\"right_local\":[";
    f2 = true;
    for (const auto& p : ll.rightBound()) {
      if (!f2) std::cout << ",";
      f2 = false;
      std::cout << "[" << p.x() << "," << p.y() << "," << p.z() << "]";
    }
    std::cout << "]}";
  }
  std::cout << "],\"areas\":[";
  first = true;
  for (const auto& ar : map->areaLayer) {
    if (!first) std::cout << ",";
    first = false;
    std::cout << "{\"id\":" << ar.id() << ",\"subtype\":\"" << esc(attr(ar.attributes(), "subtype")) << "\"}";
  }
  std::cout << "],\"stop_lines\":[";
  first = true;
  for (const auto& ls : map->lineStringLayer) {
    if (attr(ls.attributes(), "type") != "stop_line") continue;
    if (!first) std::cout << ",";
    first = false;
    std::cout << "{\"id\":" << ls.id() << ",\"n\":" << ls.size() << "}";
  }
  std::cout << "]}\n";
  return 0;
}