#include "common.inc"
camera { location <5.5, 4.5, -7.5> look_at <0,0,0> angle 44 }
union {
  difference { cylinder { <0,-0.25,0>, <0,0.25,0>, 1.3 } cylinder { <0,-1,0>, <0,1,0>, 0.3 } texture { Titanium } }
  cylinder { <0,-0.35,0>, <0,0.35,0>, 0.55 texture { Titanium } }
  torus { 0.75, 0.05 translate y*0.25 texture { Polished } }
  #for (b, 0, 47)
    box { <1.25,-0.02,-0.2>, <2.35,0.02,0.2> rotate x*38 rotate y*(360/48*b) texture { Polished } }
  #end
  torus { 2.37, 0.03 texture { Polished } }
  cylinder { <0,-0.9,0>, <0,-0.35,0>, 0.3 texture { Steel } }
  rotate x*-60 rotate y*-15
}
