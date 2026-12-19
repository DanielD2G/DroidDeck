#include <windows.h>
#include <stdio.h>

typedef DWORD (WINAPI *GetID)(void);

int main(void) {
    LARGE_INTEGER start, end, frequency;
    const unsigned calls = 500000;
    HMODULE mod = GetModuleHandleA("kernel32.dll");
    GetID getid = (GetID)GetProcAddress(mod, "GetCurrentProcessId");
    if (!getid || !QueryPerformanceFrequency(&frequency) || !frequency.QuadPart) return 1;
    DWORD pid = getid();
    for (int r = 0; r < 9; r++) {
        DWORD sum = 0;
        if (!QueryPerformanceCounter(&start)) return 1;
        for (unsigned k = 0; k < calls; k++) sum += getid();
        if (!QueryPerformanceCounter(&end)) return 1;
        if (sum != calls * pid) return 2;
        printf("%.2f ", (end.QuadPart - start.QuadPart) * 1e9 / frequency.QuadPart / calls);
    }
    puts("OK");
    return 0;
}
