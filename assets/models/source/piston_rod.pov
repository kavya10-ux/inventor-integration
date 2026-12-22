#include "common.inc"
camera { location <5.5, 4, -8> look_at <0,1.2,0> angle 32 }
union {
  // piston
  difference {
    cylinder { <0,1.7,0>, <0,3.1,0>, 0.9 }
    #for (k, 0, 2) torus { 0.9, 0.035 translate y*(2.85-k*0.16) } #end
    cylinder { <-1,2.05,0>, <1,2.05,0>, 0.24 }
    cylinder { <0,3.05,0>, <0,3.2,0>, 0.72 }
    texture { Alu }
  }
  cylinder { <0,3.02,0>, <0,3.05,0>, 0.72 texture { Alu } }
  // wrist pin
  cylinder { <-0.92,2.05,0>, <0.92,2.05,0>, 0.22 texture { Polished } }
  // connecting rod
  union {
    torus { 0.36, 0.1 rotate z*90 translate <0,2.05,0> scale <0.6,1,1> }
    prism { linear_sweep linear_spline -0.12, 0.12, 5, <-0.16,2.0>,<0.16,2.0>,<0.32,0.1>,<-0.32,0.1>,<-0.16,2.0> rotate x*-90 }
    difference {
      cylinder { <-0.22,0,0>, <0.22,0,0>, 0.72 }
      cylinder { <-0.3,0,0>, <0.3,0,0>, 0.48 }
    }
    texture { Steel }
    rotate x*0
  }
  // bearing shell
  difference { cylinder { <-0.2,0,0>, <0.2,0,0>, 0.48 } cylinder { <-0.3,0,0>, <0.3,0,0>, 0.44 } texture { Copper } }
  // cap bolts
  object { Bolt() rotate z*180 translate <0.14,-0.55,0.52> }
  object { Bolt() rotate z*180 translate <0.14,-0.55,-0.52> }
  rotate y*30
}
