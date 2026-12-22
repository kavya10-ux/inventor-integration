#include "common.inc"
camera { location <7, 3.5, -9> look_at <0,0,0> angle 30 }
union {
  // tyre
  difference {
    torus { 1.55, 0.62 rotate x*90 scale <1,1,0.75> }
    cylinder { <0,0,-1>, <0,0,1>, 1.12 }
    texture { Rubber } normal { gradient x 0.3 scale 0.08 }
  }
  // tread blocks
  #for (i, 0, 71)
    box { <-0.035,2.1,-0.36>, <0.035,2.18,-0.04> rotate z*(5*i) texture { Rubber } }
    box { <-0.035,2.1,0.04>, <0.035,2.18,0.36> rotate z*(5*i+2.5) texture { Rubber } }
  #end
  // rim
  difference {
    cylinder { <0,0,-0.46>, <0,0,0.46>, 1.2 }
    cylinder { <0,0,-0.5>, <0,0,0.5>, 1.08 }
    texture { Polished }
  }
  torus { 1.17, 0.06 rotate x*90 translate z*-0.46 texture { Polished } }
  // spokes (5 split spokes)
  #for (i, 0, 4)
    union {
      box { <-0.07,0.28,-0.5>, <0.07,1.12,-0.36> rotate z*7 }
      box { <-0.07,0.28,-0.5>, <0.07,1.12,-0.36> rotate z*-7 }
      rotate z*(72*i)
      texture { Polished }
    }
  #end
  cylinder { <0,0,-0.52>, <0,0,-0.3>, 0.32 texture { Polished } }
  #for (i, 0, 4) cylinder { <0,0.19,-0.54>, <0,0.19,-0.5>, 0.045 rotate z*(72*i+36) texture { Dark } } #end
  cylinder { <0,0,-0.56>, <0,0,-0.52>, 0.12 texture { Paint } }
  // brake disc behind spokes
  difference {
    cylinder { <0,0,-0.18>, <0,0,-0.02>, 0.95 }
    cylinder { <0,0,-0.3>, <0,0,0.1>, 0.35 }
    #for (i, 0, 23) cylinder { <0.72,0,-0.3>, <0.72,0,0.1>, 0.035 rotate z*(15*i) } #end
    texture { Steel }
  }
  // caliper
  object { Round_Box(<-0.28,0.55,-0.32>, <0.28,1.02,0.14>, 0.08, 0) rotate z*-35 texture { RedPaint } }
  rotate y*-25
}
