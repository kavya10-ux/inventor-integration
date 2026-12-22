#include "common.inc"
camera { location <6, 3, -9> look_at <0,2.1,0> angle 34 }
union {
  cylinder { <0,0.2,0>, <0,2.6,0>, 0.36 texture { Dark } }            // damper body
  cylinder { <0,2.6,0>, <0,4.1,0>, 0.12 texture { Polished } }         // piston rod
  // spring
  sphere_sweep { cubic_spline 42,
    #for (i, -1, 40) <0.62*cos(i*pi/4), 0.8 + i*0.085, 0.62*sin(i*pi/4)>, 0.075 #end
    texture { Accent } }
  cylinder { <0,0.72,0>, <0,0.8,0>, 0.78 texture { Steel } }           // lower seat
  cylinder { <0,4.2,0>, <0,4.28,0>, 0.78 texture { Steel } }           // upper seat
  cylinder { <0,4.28,0>, <0,4.6,0>, 0.45 texture { Rubber } }          // top mount
  #for (i,0,2) cylinder { <0.3,4.6,0>, <0.3,4.85,0>, 0.05 rotate y*120*i texture { Polished } } #end
  // lower eye
  difference { torus { 0.2, 0.09 rotate x*90 } cylinder { <0,0,-1>, <0,0,1>, 0.12 } translate y*0.1 texture { Steel } }
  rotate z*12 rotate y*-20
}
