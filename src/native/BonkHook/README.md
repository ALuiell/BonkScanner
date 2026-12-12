# BonkHook

Minimal NativeAOT runtime helper for Megabonk IL2CPP.

The hook detours `AlwaysManager.Update` and uses it as a main-thread dispatcher.
External callers can run `RequestRestartRun` from any thread/process; the export
only sets an atomic flag, and the actual `MapController.RestartRun` call is
drained inside the hooked Unity update.

`RequestPause` uses the same dispatcher to call the game's `PauseUi.Pause()`.
It is idempotent when `MyTime.paused` is already true and returns success only
after the game reports a paused state. The Python scanner requests this before
trying to activate the game window, so Windows foreground restrictions cannot
leave a found map running without a pause attempt.

This is the only native detour. Map readiness is intentionally owned by
`GameDataClient.wait_for_map_ready()` in Python, where keyboard and native
restart use the same transition rules.

Build with the project-local portable toolchain:

```bat
build_tools\build_native_hook.bat
```

The native build script bootstraps missing project-local tools automatically.

`build_native_hook.bat` always performs an explicit rebuild. Normal executable
packaging calls `build_native_hook.bat --if-needed`; it fingerprints the C#,
project, and MinHook inputs and skips the native toolchain when the existing DLL
already matches them.

Game Integration uses a runtime copy in `game_integration/` under the selected
data directory. Unmigrated legacy installations use the recommended data
directory for the component and keep their existing profile. The publish
output is not loaded directly, so a running game does not lock the build output.
On shutdown, `Uninitialize` removes the detour while the NativeAOT module stays
mapped until the game exits. [Microsoft does not support unloading NativeAOT
libraries](https://learn.microsoft.com/en-us/dotnet/core/deploying/native-aot/libraries).
Close the game before switching editions if a helper from a different location
is already loaded.

The publish output must contain:

- `BonkScanner.GameIntegration.dll`

The build script bootstraps a local .NET SDK into `.tools\dotnet` and a
portable MSVC/Windows SDK toolchain into `.tools\msvc` when they are missing.
NuGet packages/cache and dotnet CLI state are also redirected into `.tools`
so script-driven builds do not need to write into `%USERPROFILE%\.nuget`.
Those downloaded toolchain folders are local developer artifacts and are not
committed. The bootstrap uses Windows PowerShell and requires internet access
the first time it runs. The wrapper also tells NativeAOT to use the prepared
environment-provided linker toolchain. Subsequent `build_exe.bat` runs do not
start either toolchain unless a native input changed.

Running bare `dotnet publish native\BonkHook -c Release -r win-x64` from a
normal shell is not the supported workflow; use `build_tools\build_native_hook.bat` so the
MSVC/Windows SDK environment is prepared correctly and the local NuGet cache
layout is applied.

MinHook is statically linked from `native/BonkHook/libs/libMinHook.x64.lib`;
no separate `MinHook.x64.dll` is required at runtime.

Fallback: if portable MSVC bootstrap fails, install Visual Studio Build Tools
with the Desktop development with C++ workload. NativeAOT on Windows still needs
an MSVC-compatible linker and Windows SDK for the publish step.
