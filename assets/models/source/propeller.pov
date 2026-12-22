#include "common.inc"
camera { location <6, 2.5, -8.5> look_at <0,0,0> angle 36 }
union {
  // cowling stub
  lathe { cubic_spline 6, <0.2,-0.2>, <0.62,0>, <0.8,0.6>, <0.85,1.6>, <0.85,2.0>, <0.7,2.2> rotate z*-90 translate x*0.2 texture { Paint } }
  // spinner
  sphere { 0, 0.6 scale <1.5,1,1> translate x*-0.1 texture { Polished } }
  cylinder { <0,0,0>, <0.35,0,0>, 0.62 texture { Polished } }
  // blades
  #for (b, 0, 2)
    union {
      sphere { <0,0,0>, 1 scale <0.07,1.7,0.36> translate y*1.95 }
      cylinder { <0,0.3,0>, <0,0.8,0>, 0.12 }
      box { <-0.07,3.38,-0.25>, <0.07,3.62,0.25> texture { Yellow } }   // painted tips
      rotate y*55 rotate x*(120*b+15)
      texture { Dark }
    }
  #end
  rotate y*-55
}
