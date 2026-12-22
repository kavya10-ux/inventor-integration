#include "common.inc"
camera { location <5, 5.5, -12> look_at <0,0,0> angle 42 }
#macro Web(X, A)
  union {
    object { Round_Box(<X-0.12,-0.55,-0.42>, <X+0.12,1.05,0.42>, 0.08, 0) }
    difference { cylinder { <X-0.12,0,0>, <X+0.12,0,0>, 0.95 } plane { -y, 0.2 } }  // counterweight
    rotate x*A
  }
#end
union {
  #declare Ang = array[4] { 0, 180, 180, 0 };
  #for (c, 0, 3)
    #local X0 = -2.7 + c*1.5;
    cylinder { <X0-0.35,0,0>, <X0,0,0>, 0.34 }                         // main journal
    object { Web(X0+0.12, Ang[c]) }
    cylinder { <X0+0.24,0.65,0>, <X0+1.0,0.65,0>, 0.3 rotate x*Ang[c] } // crank pin
    object { Web(X0+1.12, Ang[c]) }
  #end
  cylinder { <3.3,0,0>, <3.8,0,0>, 0.34 }
  texture { Polished }
}
// front snout + pulley, rear flange
cylinder { <-3.05,0,0>, <-3.7,0,0>, 0.22 texture { Polished } }
difference { cylinder { <-3.7,0,0>, <-4.0,0,0>, 0.62 } #for (g,0,5) torus { 0.62, 0.03 rotate z*90 translate x*(-3.72-g*0.05) } #end texture { Dark } }
difference { cylinder { <3.8,0,0>, <4.05,0,0>, 0.85 } #for (i,0,5) cylinder { <3.7,0.55,0>, <4.2,0.55,0>, 0.07 rotate x*(60*i) } #end texture { Steel } }
