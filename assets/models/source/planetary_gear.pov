#include "common.inc"
camera { location <3, 7, -7> look_at <0,0,0> angle 34 }
union {
  // ring gear (internal teeth)
  difference {
    cylinder { <0,0,0>, <0,0.5,0>, 2.4 }
    cylinder { <0,-0.1,0>, <0,0.6,0>, 1.95 }
    texture { Steel }
  }
  #for (i, 0, 59) box { <-0.055,0,1.8>, <0.055,0.5,1.97> rotate y*6*i texture { Steel } } #end
  #for (i, 0, 11) object { Bolt() translate <2.2,0.5,0> rotate y*(30*i+15) } #end
  // sun
  object { Gear(0.58, 0.5, 16, 0.18) translate y*0.02 texture { Polished } }
  cylinder { <0,0,0>, <0,1.1,0>, 0.18 texture { Polished } }
  // planets
  #for (p, 0, 2)
    union { object { Gear(0.55, 0.46, 16, 0.12) } cylinder { <0,0,0>, <0,0.7,0>, 0.12 } translate <1.26,0.04,0> rotate y*(-(120*p+10)) texture { Accent } }
  #end
  // carrier arms
  #for (p, 0, 2) box { <0,0.72,-0.14>, <1.26,0.82,0.14> rotate y*(-(120*p+10)) texture { Paint } } #end
  cylinder { <0,0.72,0>, <0,0.84,0>, 0.4 texture { Paint } }
  rotate y*-20
}
