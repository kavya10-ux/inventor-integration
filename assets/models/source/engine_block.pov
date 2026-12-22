#include "common.inc"
camera { location <8, 7, -10> look_at <0,1.4,0> angle 36 }
union {
  object { Round_Box(<-2.6,0,-1.1>, <2.6,2.2,1.1>, 0.12, 0) texture { Cast } }        // block
  #for (rx, -2.2, 2.2, 0.55) box { <rx-0.04,0.2,-1.18>, <rx+0.04,2.0,-1.05> texture { Cast } } #end
  object { Round_Box(<-2.5,2.2,-1.0>, <2.5,2.9,1.0>, 0.1, 0) texture { Alu } }        // head
  object { Round_Box(<-2.3,2.9,-0.8>, <2.3,3.35,0.8>, 0.2, 0) texture { Paint } }     // valve cover
  #for (i, 0, 3)
    cylinder { <-1.65+i*1.1,3.35,0>, <-1.65+i*1.1,3.55,0>, 0.14 texture { Rubber } }  // coil packs
    box { <-1.8+i*1.1,3.45,-0.12>, <-1.5+i*1.1,3.75,0.12> texture { Dark } }
  #end
  // intake runners
  #for (i, 0, 3)
    sphere_sweep { b_spline 4, <-1.65+i*1.1,2.55,-1.0>, 0.18, <-1.65+i*1.1,2.55,-1.05>, 0.18, <-1.65+i*1.1,2.1,-1.9>, 0.18, <-1.65+i*1.1*0.4,1.7,-2.2>, 0.18 texture { Alu } }
  #end
  object { Round_Box(<-2.1,1.35,-2.45>, <1.3,1.95,-1.95>, 0.2, 0) texture { Alu } }  // plenum
  cylinder { <1.3,1.65,-2.2>, <1.9,1.65,-2.2>, 0.3 texture { Dark } }               // throttle body
  // exhaust manifold (back)
  #for (i, 0, 3)
    sphere_sweep { b_spline 4, <-1.65+i*1.1,2.5,1.0>, 0.15, <-1.65+i*1.1,2.5,1.05>, 0.15, <-1.65+i*1.1,2.0,1.7>, 0.15, <0,1.5,1.9>, 0.15 texture { Steel } }
  #end
  // oil pan
  object { Round_Box(<-2.4,-0.8,-0.9>, <2.4,0.05,0.9>, 0.15, 0) texture { Dark } }
  // front pulleys + belt
  cylinder { <2.6,0.6,0>, <2.85,0.6,0>, 0.55 texture { Dark } }
  cylinder { <2.6,2.4,0>, <2.85,2.4,0>, 0.42 texture { Steel } }
  cylinder { <2.6,1.4,-0.9>, <2.85,1.4,-0.9>, 0.28 texture { Steel } }
  // alternator
  cylinder { <2.0,1.4,-1.35>, <2.85,1.4,-1.35>, 0.42 texture { Alu } }
  // oil filter
  cylinder { <0.8,0.6,-1.1>, <0.8,0.6,-1.7>, 0.3 texture { Accent } }
  rotate y*-10
}
