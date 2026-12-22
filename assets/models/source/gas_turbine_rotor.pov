#include "common.inc"
camera { location <4.5, 4, -11> look_at <0.2,0,0> angle 40 }
#macro Stage(X, R, N, T)
  union {
    cylinder { <X-0.08,0,0>, <X+0.08,0,0>, R*0.6 }
    #for (b, 0, N-1)
      box { <-0.02,R*0.58,-0.1>, <0.02,R,0.1> rotate y*35 rotate x*(360/N*b) translate X*x }
    #end
    texture { T }
  }
#end
union {
  cylinder { <-3.6,0,0>, <3.6,0,0>, 0.22 texture { Polished } }
  cone { <-3.1,0,0>, 0.45, <0.5,0,0>, 0.35 texture { Steel } }
  object { Stage(-2.9, 1.25, 28, Titanium) }
  object { Stage(-2.4, 1.15, 30, Titanium) }
  object { Stage(-1.9, 1.05, 32, Titanium) }
  object { Stage(-1.4, 0.98, 34, Titanium) }
  object { Stage(-0.9, 0.92, 36, Titanium) }
  object { Stage(-0.45, 0.86, 38, Titanium) }
  cylinder { <0.1,0,0>, <1.3,0,0>, 0.5 texture { Cast } }   // combustor section shaft sleeve
  object { Stage(1.7, 1.1, 30, Copper) }
  object { Stage(2.2, 1.2, 28, Copper) }
  object { Stage(2.7, 1.3, 26, Copper) }
  cylinder { <3.6,0,0>, <3.9,0,0>, 0.5 texture { Steel } }
  rotate y*-25
}
