#include "common.inc"
camera { location <6, 5, -8.5> look_at <0,0.2,0> angle 34 }
union {
  // turbine housing (snail) - hot side
  union {
    torus { 1.05, 0.55 rotate z*90 }
    cylinder { <-0.35,0,0>, <0.35,0,0>, 1.1 }
    cylinder { <0,-1.0,-0.5>, <0,-1.9,-0.5>, 0.5 }                  // inlet flange neck
    box { <-0.7,-2.0,-1.1>, <0.7,-1.85,0.1> }
    cylinder { <-0.4,0,0>, <-1.3,0,0>, 0.55 }                        // outlet
    texture { Cast } translate x*-1.6
  }
  // center housing
  cylinder { <-1.2,0,0>, <0.2,0,0>, 0.52 texture { Steel } }
  cylinder { <-0.6,0.5,0>, <-0.6,0.9,0>, 0.12 texture { Copper } }  // oil line fitting
  // compressor housing (aluminium) with open inlet
  difference {
    union { torus { 1.2, 0.5 rotate z*90 } cylinder { <-0.3,0,0>, <0.4,0,0>, 1.3 } cylinder { <0.4,0,0>, <1.5,0,0>, 0.72 } }
    cylinder { <0,0,0>, <1.6,0,0>, 0.58 }
    texture { Alu } translate x*0.6
  }
  cylinder { <-0.2,1.2,-0.5>, <-0.2,2.0,-0.5>, 0.45 texture { Alu } translate x*0.6 }  // outlet pipe
  // compressor wheel visible in inlet
  union {
    cone { <0,0,0>, 0.55, <0.9,0,0>, 0.12 }
    #for (b, 0, 11)
      box { <0,-0.012,0.1>, <0.85,0.012,0.55> rotate x*(30*b) rotate y*-8 }
    #end
    texture { Polished } translate x*0.75
  }
  sphere { <1.75,0,0>, 0.06 texture { Polished } }
  // V-band clamps
  torus { 1.12, 0.06 rotate z*90 translate x*-1.2 texture { Steel } }
  rotate y*-62
}
