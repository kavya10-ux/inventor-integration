#version 3.7;
#include "colors.inc"
#include "shapes.inc"
#include "metals.inc"
#include "finish.inc"
global_settings { assumed_gamma 1.0 ambient_light rgb 0.35 }
background { rgbt <0,0,0,1> }

camera { perspective location <9.5, 6.8, -11.5> look_at <0.2, 1.05, 0> angle 33 }

light_source { <14, 22, -16> color rgb 0.95 area_light <6,0,0>, <0,0,6>, 5, 5 adaptive 1 jitter }
light_source { <-16, 10, -8> color rgb 0.35 shadowless }
light_source { <4, 6, 16> color rgb 0.3 shadowless }

// reflections only (background stays transparent via +UA)
sphere { 0, 200 hollow pigment { gradient y color_map { [0 rgb <0.10,0.11,0.14>] [0.5 rgb <0.55,0.58,0.64>] [0.52 rgb <0.9,0.92,0.96>] [1 rgb <0.35,0.4,0.55>] } scale 400 translate -200*y }
  finish { ambient 1 diffuse 0 } no_image no_shadow }

#declare Steel = texture { pigment { rgb <0.55,0.57,0.61> } finish { ambient 0.12 diffuse 0.6 specular 0.55 roughness 0.02 metallic reflection { 0.12, 0.25 } brilliance 2 }
 }
#declare Cast = texture { pigment { rgb <0.46,0.48,0.52> } finish { ambient 0.14 diffuse 0.72 specular 0.25 roughness 0.05 metallic reflection 0.04 } normal { granite 0.04 scale 0.5 } }
#declare Polished = texture { pigment { rgb <0.7,0.72,0.75> } finish { ambient 0.08 diffuse 0.35 specular 0.9 roughness 0.004 metallic reflection { 0.35, 0.55 } } }
#declare Paint = texture { pigment { rgb <0.10,0.15,0.40> } finish { ambient 0.15 diffuse 0.65 specular 0.45 roughness 0.01 reflection 0.06 } }  // aktiv navy
#declare Accent = texture { pigment { rgb <0.25,0.45,0.85> } finish { ambient 0.15 diffuse 0.6 specular 0.6 roughness 0.01 reflection 0.1 } }
#declare Dark = texture { pigment { rgb <0.12,0.12,0.14> } finish { ambient 0 diffuse 0.5 specular 0.4 roughness 0.02 } }

#macro Gear(R, W, N, Hole)
  difference {
    union {
      cylinder { <0,0,0>, <0,W,0>, R }
      #local i = 0;
      #while (i < N)
        box { <-R*pi/N*0.55, 0, R-0.03>, <R*pi/N*0.55, W, R+0.15> rotate y*(360/N*i) }
        #local i = i + 1;
      #end
    }
    cylinder { <0,-0.1,0>, <0,W+0.1,0>, Hole }
    #local k = 0;
    #while (k < 6)
      cylinder { <R*0.55,-0.1,0>, <R*0.55,W+0.1,0>, R*0.14 rotate y*(60*k+30) }
      #local k = k + 1;
    #end
    torus { R*0.78, W*0.25 translate y*W sturm }
  }
#end

#macro Bolt(L)
  union {
    prism { linear_sweep linear_spline 0, 0.12, 7,
      <0.11,0>,<0.055,0.095>,<-0.055,0.095>,<-0.11,0>,<-0.055,-0.095>,<0.055,-0.095>,<0.11,0> }
    cylinder { <0,0.12,0>, <0,0.15,0>, 0.07 }
    texture { Polished }
  }
#end

#macro BoltCircle(Rc, N, H)
  #local b = 0;
  #while (b < N)
    object { Bolt(0) translate <Rc,H,0> rotate y*(360/N*b) }
    #local b = b + 1;
  #end
#end

union {
  // ── base plate (painted) ───────────────────────────────
  object { Round_Box(<-3.1,0,-1.9>, <3.1,0.32,1.9>, 0.06, 0) texture { Paint } }
  // mounting feet holes + bolts
  #for (sx, -1, 1, 2) #for (sz, -1, 1, 2)
    object { Bolt(0) translate <sx*2.75, 0.32, sz*1.55> }
  #end #end

  // ── main housing ───────────────────────────────────────
  difference {
    object { Round_Box(<-2.3,0.32,-1.35>, <1.6,2.55,1.35>, 0.28, 0) }
    object { Round_Box(<-2.1,0.5,-1.6>, <1.4,2.35,-1.25>, 0.18, 0) }   // front recess
    texture { Cast }
  }
  // ribs
  #for (rx, -2.0, 1.4, 3.3)
    box { <rx-0.05,0.32,-1.42>, <rx+0.05,2.1,-1.25> texture { Cast } }
  #end
  // top cover + bolts
  object { Round_Box(<-2.05,2.55,-1.1>, <1.35,2.72,1.1>, 0.07, 0) texture { Cast } }
  #for (bx, -1.85, 1.2, 0.76) object { Bolt(0) translate <bx,2.72,-0.9> } object { Bolt(0) translate <bx,2.72,0.9> } #end
  // breather cap
  cylinder { <-0.4,2.72,0>, <-0.4,3.0,0>, 0.16 texture { Dark } }
  sphere { <-0.4,3.0,0>, 0.16 scale <1,0.5,1> texture { Dark } }

  // ── bearing housing + output shaft (right) ─────────────
  cylinder { <1.6,1.35,0>, <2.25,1.35,0>, 0.82 texture { Cast } }
  cylinder { <2.25,1.35,0>, <2.4,1.35,0>, 0.9 texture { Steel } }
  union { BoltCircle(0.7, 8, 0.005) rotate z*-90 translate <2.4,1.35,0> }
  cylinder { <2.38,1.35,0>, <3.9,1.35,0>, 0.34 texture { Polished } }
  difference {
    cylinder { <3.9,1.35,0>, <4.35,1.35,0>, 0.36 }
    box { <3.95,1.6,-0.07>, <4.4,1.8,0.07> }
    texture { Accent }
  }
  // key
  box { <3.0,1.62,-0.07>, <3.7,1.74,0.07> texture { Steel } }

  // ── input side: exposed gear train (left) ──────────────
  cylinder { <-2.29,1.55,0>, <-2.54,1.55,0>, 0.8 texture { Cast } }
  union {
    object { Gear(1.0, 0.32, 36, 0.28) }
    cylinder { <0,-0.05,0>, <0,0.5,0>, 0.34 }
    texture { Steel }
    rotate z*90 translate <-2.55,1.55,0>
  }
  union {
    object { Gear(0.52, 0.32, 20, 0.14) }
    cylinder { <0,-0.05,0>, <0,0.45,0>, 0.2 }
    texture { Polished }
    rotate z*90 translate <-2.6,2.75,-1.06>
  }
  // input shaft
  cylinder { <-2.55,1.55,0>, <-3.5,1.55,0>, 0.2 texture { Polished } }
  cylinder { <-3.5,1.55,0>, <-3.75,1.55,0>, 0.23 texture { Accent } }

  // front inspection plate + bolts
  object { Round_Box(<-1.7,0.8,-1.5>, <0.9,2.05,-1.38>, 0.05, 0) texture { Steel } }
  #for (px, -1.5, 0.8, 0.75) object { Bolt(0) rotate x*-90 translate <px,1.95,-1.5> } object { Bolt(0) rotate x*-90 translate <px,0.9,-1.5> } #end

  // oil gauge
  cylinder { <1.1,0.8,-1.36>, <1.1,0.8,-1.5>, 0.15 texture { Dark } }
  cylinder { <1.1,0.8,-1.5>, <1.1,0.8,-1.52>, 0.1 pigment { rgb <0.9,0.75,0.2> } finish { specular 0.6 } }

  rotate y*-8
}

// soft ground shadow catcher (transparent where no shadow)
plane { y, 0 pigment { rgbt <1,1,1,1> } finish { ambient 0 diffuse 0 } no_image no_reflection }
