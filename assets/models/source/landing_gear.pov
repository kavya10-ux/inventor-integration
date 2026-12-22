#include "common.inc"
camera { location <8, 4, -11> look_at <0,2.1,0> angle 36 }
union {
  cylinder { <0,1.3,0>, <0,4.2,0>, 0.28 texture { Paint } }         // outer cylinder
  cylinder { <0,0.45,0>, <0,1.35,0>, 0.2 texture { Polished } }     // chrome piston
  cylinder { <-0.35,4.2,0>, <0.35,4.2,0>, 0.2 texture { Steel } }   // pivot
  // torque links
  union {
    box { <-0.05,1.0,-0.45>, <0.05,1.7,-0.35> rotate x*20 }
    box { <-0.05,0.55,-0.45>, <0.05,1.1,-0.35> rotate x*-20 translate z*0.05 }
    texture { Steel }
  }
  // drag brace
  cylinder { <0,3.2,0>, <0,4.6,1.8>, 0.1 texture { Paint } }
  // axle + wheels
  cylinder { <-1.1,0.45,0>, <1.1,0.45,0>, 0.14 texture { Steel } }
  #for (s, -1, 1, 2)
    union {
      torus { 0.62, 0.3 rotate z*90 texture { Rubber } }
      cylinder { <-0.26,0,0>, <0.26,0,0>, 0.5 texture { Alu } }
      cylinder { <-0.3,0,0>, <0.3,0,0>, 0.18 texture { Polished } }
      #for (i,0,7) cylinder { <-0.31,0.32,0>, <-0.28,0.32,0>, 0.04 rotate x*(45*i) texture { Dark } } #end
      translate <s*0.72,0.45,0>
    }
  #end
  rotate y*-30
}
