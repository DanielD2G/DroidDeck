#version 460
layout(set=0,binding=0,std430) readonly buffer Data { uvec4 record[]; };
layout(push_constant) uniform Plan { uint row; };
layout(location=0) in uint tag;
layout(location=0) flat out uvec4 result;
void main() {
    uint id = uint(gl_InstanceIndex);
    uint r = id * 32u;
    uvec4 x = record[r + 1] * record[r + 3] + record[r + 5];
    uvec4 y = record[r + 8] * record[r + 10] + record[r + 12];
    uvec4 z = record[r + 14] * record[r + 17] + record[r + 22];
    uvec4 a = (x ^ y) + z;
    result = a ^ uvec4(id, gl_BaseInstance, tag, gl_DrawID + gl_BaseVertex);
    vec2 v = vec2((gl_VertexIndex - gl_BaseVertex) == 1 ? 2 : 0,
                  (gl_VertexIndex - gl_BaseVertex) == 2 ? 2 : 0);
    gl_Position = vec4((vec2(id, row) + v) * vec2(2.0/32.0, 2.0/8.0) - 1.0, 0, 1);
}
