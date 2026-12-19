# ARM64EC exit cost on the Legion

This opt-in experiment measures repeated calls from x86-64 to a native Windows API.
The patch skips an FPCR write when both AH and NEP are already clear. It uses X16
as scratch, as the return path does, and leaves NZCV untouched.

1. Use a scratch copy of FEX `89de358` with the DroidDeck-Proton `eeeb222d`
   patch series applied. Build the `arm64ecfex` target once with the Proton
   SDK and retain the resulting `libarm64ecfex.dll` as the control.
2. Run `patch -p1 < /path/to/conditional.patch` in that copy and rebuild the same target.
3. Compile the probe with `x86_64-w64-mingw32-clang -O2 -s probe.c -o probe.exe`.
4. On the tablet use a separate copy of the Proton files and a disposable Wine prefix.
   Run the probe once to initialize Wine. Wait for that prefix's wineserver to exit
   before changing variants. Install the test DLL in both the copy's
   `lib/wine/aarch64-windows` and the prefix's `drive_c/windows/system32`.
5. Run each DLL with `FEX_HOSTFEATURES` unset and with `FEX_HOSTFEATURES=disableafp`.
   Use the same CPU and repeat in reverse order. Each number is elapsed ns per call
   over 500,000 calls. Scheduling and thermal limits affect the result.

AFP can change the cost of translated floating point operations too. Check game
correctness and frame times separately before considering a per-game setting.
