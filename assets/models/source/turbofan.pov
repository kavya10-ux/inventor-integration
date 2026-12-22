#include "common.inc"
camera { location <7, 3.4, -9> look_at <0,0,0> angle 38 }
union {
  // nacelle (lathe profile around x)
  lathe { cubic_spline 9, <1.35,-2.6>, <1.35,-2.4>, <1.48,-2.0>, <1.52,-1.0>, <1.45,0.8>, <1.2,2.2>, <1.12,2.4>, <1.3,-2.5>, <1.3,-2.5>
    rotate z*-90 texture { White } }
  lathe { linear_spline 4, <1.28,-2.4>, <1.3,-1.0>, <1.25,1.0>, <1.05,2.3> rotate z*-90 texture { Alu } }
  torus { 1.34, 0.08 rotate z*90 translate x*-2.45 texture { Polished } }
  // spinner
  sphere { 0, 0.42 scale <1.4,1,1> translate x*-1.9 texture { Dark } }
  // fan blades
  #for (b, 0, 21)
    box { <-0.02,0.35,-0.16>, <0.02,1.26,0.16> rotate y*28 translate x*-1.75 rotate x*(360/22*b) texture { Titanium } }
  #end
  // core + exhaust
  cylinder { <-1.6,0,0>, <2.9,0,0>, 0.72 texture { Steel } }
  cone { <2.9,0,0>, 0.72, <3.5,0,0>, 0.58 texture { Cast } }
  cone { <3.2,0,0>, 0.42, <4.0,0,0>, 0.05 texture { Cast } }
  rotate y*205
}
