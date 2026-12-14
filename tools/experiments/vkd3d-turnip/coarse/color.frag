#version 450
layout(location=0) out vec4 color;
void main() {
    color = vec4(gl_FragCoord.xy/64.,1.,1.);
}
