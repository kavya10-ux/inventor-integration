#version 3.7;
#include "colors.inc"
#include "shapes.inc"
#include "transforms.inc"
global_settings { assumed_gamma 1.0 ambient_light rgb 0.35 max_trace_level 8 }
background { rgbt <0,0,0,1> }
light_source { <14, 22, -16> color rgb 0.95 area_light <6,0,0>, <0,0,6>, 5, 5 adaptive 1 jitter }
light_source { <-16, 10, -8> color rgb 0.35 shadowless }
light_source { <4, 6, 16> color rgb 0.3 shadowless }
sphere { 0, 200 hollow pigment { gradient y color_map { [0 rgb <0.10,0.11,0.14>] [0.5 rgb <0.55,0.58,0.64>] [0.52 rgb <0.9,0.92,0.96>] [1 rgb <0.35,0.4,0.55>] } scale 400 translate -200*y }
  finish { ambient 1 diffuse 0 } no_image no_shadow }

#declare Steel = texture { pigment { rgb <0.55,0.57,0.61> } finish { ambient 0.12 diffuse 0.6 specular 0.55 roughness 0.02 metallic reflection { 0.12, 0.25 } brilliance 2 } }
#declare Cast = texture { pigment { rgb <0.46,0.48,0.52> } finish { ambient 0.14 diffuse 0.72 specular 0.25 roughness 0.05 metallic reflection 0.04 } normal { granite 0.04 scale 0.5 } }
#declare Alu = texture { pigment { rgb <0.70,0.72,0.75> } finish { ambient 0.12 diffuse 0.62 specular 0.5 roughness 0.03 metallic reflection 0.08 } }
#declare Polished = texture { pigment { rgb <0.7,0.72,0.75> } finish { ambient 0.08 diffuse 0.35 specular 0.9 roughness 0.004 metallic reflection { 0.35, 0.55 } } }
#declare Titanium = texture { pigment { rgb <0.62,0.60,0.58> } finish { ambient 0.1 diffuse 0.5 specular 0.7 roughness 0.01 metallic reflection { 0.2, 0.4 } } }
#declare Paint = texture { pigment { rgb <0.10,0.15,0.40> } finish { ambient 0.15 diffuse 0.65 specular 0.45 roughness 0.01 reflection 0.06 } }
#declare Accent = texture { pigment { rgb <0.25,0.45,0.85> } finish { ambient 0.15 diffuse 0.6 specular 0.6 roughness 0.01 reflection 0.1 } }
#declare RedPaint = texture { pigment { rgb <0.72,0.12,0.10> } finish { ambient 0.15 diffuse 0.65 specular 0.6 roughness 0.01 reflection 0.08 } }
#declare Yellow = texture { pigment { rgb <0.92,0.70,0.12> } finish { ambient 0.15 diffuse 0.65 specular 0.5 roughness 0.01 reflection 0.06 } }
#declare White = texture { pigment { rgb <0.9,0.91,0.93> } finish { ambient 0.15 diffuse 0.7 specular 0.5 roughness 0.01 reflection 0.05 } }
#declare Dark = texture { pigment { rgb <0.12,0.12,0.14> } finish { ambient 0.1 diffuse 0.5 specular 0.4 roughness 0.02 } }
#declare Rubber = texture { pigment { rgb <0.07,0.07,0.08> } finish { ambient 0.1 diffuse 0.55 specular 0.12 roughness 0.08 } }
#declare Copper = texture { pigment { rgb <0.72,0.42,0.26> } finish { ambient 0.12 diffuse 0.55 specular 0.7 roughness 0.01 metallic reflection 0.2 } }
#declare Ceramic = texture { pigment { rgb <0.95,0.94,0.9> } finish { ambient 0.18 diffuse 0.7 specular 0.6 roughness 0.005 } }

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
  }
#end
#macro Bolt()
  union {
    prism { linear_sweep linear_spline 0, 0.12, 7, <0.11,0>,<0.055,0.095>,<-0.055,0.095>,<-0.11,0>,<-0.055,-0.095>,<0.055,-0.095>,<0.11,0> }
    cylinder { <0,0.12,0>, <0,0.15,0>, 0.07 }
    texture { Polished }
  }
#end
