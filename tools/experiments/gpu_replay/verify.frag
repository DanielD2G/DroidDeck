#version 460
layout(location=0) in vec4 a;
layout(location=1) in vec4 b;
layout(location=3) in vec2 uv;
layout(location=4, component=3) in float w;
layout(location=6) in vec4 t;
layout(location=0) out vec4 color;

#ifdef MRT
layout(location=1) out vec4 rt1;
layout(location=2) out vec4 rt2;
layout(location=3) out vec2 rt3;
layout(location=4) out vec2 rt4;
#endif

void main() {
    vec3 signature = abs(a.xyz) + abs(b.xyz) + abs(vec3(uv, w + gl_FragCoord.z)) + abs(t.xyw) + abs(vec3(a.w, b.w, 0.0));
    color = vec4(fract(abs(signature)), 1.0);
#ifdef MRT
    rt1 = color.yzxw;
    rt2 = color.zxyw;
    rt3 = color.yz;
    rt4 = color.xz;
#endif
}
