#version 450

layout(location = 0) out uvec4 result;

void main() {
    uint i = uint(gl_FragCoord.y) * 1920 + uint(gl_FragCoord.x);
    uvec4 seed = i * 4 + uvec4(0, 1, 2, 3);
    seed = seed * 0x9e3779b9u + 0x8da6b343u;
    seed ^= seed >> 16;
    vec4 s = vec4(seed & 1u) * 2.0 - 1.0;
    vec4 v = vec4(seed & 65535u);
    for (uint j = 0; j < 128; ++j) {
        v = fma(v, s, vec4(1.0));
        v = fma(v, s, vec4(2.0));
        v = fma(v, s, vec4(3.0));
        v = fma(v, s, vec4(4.0));
        v = fma(v, s, vec4(5.0));
        v = fma(v, s, vec4(6.0));
        v = fma(v, s, vec4(7.0));
        v = fma(v, s, vec4(8.0));
    }
    result = uvec4(v);
}
