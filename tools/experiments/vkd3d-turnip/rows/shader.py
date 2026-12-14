"""Emit four unrolled rows of buffer fetches for a subgroup test."""

import argparse


def shader(width):
    lines = [
        "#version 450",
        "layout(local_size_x=8,local_size_y=8) in;",
        "layout(set=0,binding=0,std430) writeonly buffer Output {uint values[];};",
        "layout(set=0,binding=1) uniform usamplerBuffer data;",
        "layout(push_constant) uniform PC {uint mask;uint offset;uint reserved;} pc;",
        "void main() {",
        "   uint g=gl_WorkGroupID.x, i=g*64u+gl_LocalInvocationIndex;",
    ]
    for r in range(4):
        lines.append(
            f"   uint b{r}=((g*{16*r+19}u + pc.offset*{9*r+3}u)&pc.mask)*{width}u;"
        )
    for r in range(4):
        for j in range(width):
            lines.append(f"   uvec4 t{r}_{j}=texelFetch(data,int(b{r}+{j}u));")
    lines.append("   uvec4 result=uvec4(1,2,3,4);")
    for r in range(4):
        for j in range(width):
            lines.append(f"   result+=t{r}_{j}*((i^{r*8+j+1}u)|1u);")
    lines.extend(["   values[i]=result.x^result.y^result.z^result.w;", "}"])
    return "\n".join(lines)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("width", type=int, choices=range(4, 9))
    print(shader(parser.parse_args().width))
