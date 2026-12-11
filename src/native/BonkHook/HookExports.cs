using System;
using System.Runtime.CompilerServices;
using System.Runtime.InteropServices;
using System.Threading;

namespace BonkHook;

internal static unsafe class HookExports
{
    private const nuint AlwaysManagerUpdateOffset = 0x4F7520;
    private const nuint MapControllerRestartRunOffset = 0x4220B0;
    private const nuint PauseUiPauseOffset = 0x556CE0;
    private const nuint UiManagerTypeInfoOffset = 0x2F9A528;
    private const nuint MyTimeTypeInfoOffset = 0x2F62398;
    private const int UiManagerPauseOffset = 0x40;
    private const nuint SaveManagerGetInstanceOffset = 0x525700;
    private const nuint SaveManagerSaveConfigOffset = 0x524CC0;
    private const nuint CurrentSettingsBetterUpdateCfSettingsOffset = 0x366150;
    private const nuint CurrentSettingsBetterUpdateCfSettingsMethodInfoOffset = 0x2FB38A8;
    private const nuint AlwaysManagerTypeInfoOffset = 0x2F6BAA8;
    private const nuint CurrentSettingsTypeInfoOffset = 0x2F82E88;
    private const int ClassStaticFieldsOffset = 0xB8;
    private const int AlwaysManagerInstanceOffset = 0x0;
    private const int CurrentSettingsInstanceOffset = 0x0;
    private const int SaveManagerConfigOffset = 0x20;
    private const int ConfigSaveFileGameSettingsOffset = 0x18;
    private const int ConfigSaveFileVisualsSettingsOffset = 0x38;
    private const int CFGameSettingsAutoSelectUpgradesOffset = 0x68;
    private const int CFGameSettingsSkipChestAnimationOffset = 0x78;
    private const int CFVisualsSettingsParticleOpacityOffset = 0x1C;
    private const int MH_OK = 0;
    private const int MH_ERROR_ALREADY_INITIALIZED = 1;
    private const int MH_ERROR_NOT_INITIALIZED = 2;
    private const int MH_ERROR_NOT_CREATED = 4;
    private const int MH_ERROR_ENABLED = 5;
    private const int MH_ERROR_DISABLED = 6;
    private const int HookStateStopped = 0;
    private const int HookStateReady = 1;
    private const int HookStateTransition = 2;
    private const int HookStateFaulted = 3;
    private const int ToggleSettingSkipChestAnimation = 1;
    private const int ToggleSettingAutoSelectUpgrades = 2;
    private const int ToggleSettingParticlesOpacity = 3;
    private const int GetAllSettingsRequest = 4;
    private const int GetAllSettingsResponseBase = 0x100;
    private const float ParticlesOpacityEnabledValue = 0.5f;
    private const float ParticlesOpacityDisabledValue = 0.0f;

    private static readonly byte[] ExpectedAlwaysManagerUpdateBytes =
    [
        0x48, 0x89, 0x5C, 0x24, 0x08, 0x57, 0x48, 0x83,
        0xEC, 0x20, 0x80, 0x3D, 0x64, 0xB8, 0xC7, 0x02,
    ];
    private static readonly byte[] ExpectedPauseUiPauseBytes =
    [
        0x48, 0x89, 0x5C, 0x24, 0x08, 0x57, 0x48, 0x83, 0xEC, 0x20,
    ];

    private static IntPtr _originalAlwaysManagerUpdate;
    private static IntPtr _installedUpdateTarget;
    private static int _drainInFlight;
    private static IntPtr _gameAssembly;
    private static IntPtr _mapControllerRestartRun;
    private static IntPtr _saveManagerGetInstance;
    private static IntPtr _saveManagerSaveConfig;
    private static IntPtr _currentSettingsBetterUpdateCfSettings;
    private static IntPtr _currentSettingsBetterUpdateCfSettingsMethodInfo;
    private static IntPtr _il2CppStringNew;
    private static IntPtr _il2CppValueBox;
    private static IntPtr _il2CppGetCorlib;
    private static IntPtr _il2CppClassFromName;
    private static IntPtr _systemInt32Class;
    private static IntPtr _systemSingleClass;
    private static int _installed;
    private static int _restartRunRequested;
    private static int _pauseRequested;
    private static int _pauseResult;
    private static int _pauseInFlight;
    private static int _toggleSettingRequest;
    private static int _toggleSettingResult;
    private static int _getSettingRequest;
    private static int _getSettingResult;

    [UnmanagedCallersOnly(EntryPoint = "Initialize")]
    public static uint Initialize(IntPtr _)
    {
        int previousState = Interlocked.CompareExchange(
            ref _installed,
            HookStateTransition,
            HookStateStopped);
        if (previousState == HookStateReady)
        {
            return 0;
        }
        if (previousState == HookStateTransition)
        {
            return 13;
        }
        if (previousState != HookStateStopped)
        {
            return 14;
        }

        IntPtr alwaysManagerUpdate = IntPtr.Zero;
        bool minHookReady = false;
        bool updateHookCreated = false;
        try
        {
            IntPtr gameAssembly = GetModuleHandleW("GameAssembly.dll");
            if (gameAssembly == IntPtr.Zero)
            {
                return AbortInitialization(10, alwaysManagerUpdate, updateHookCreated, minHookReady);
            }

            alwaysManagerUpdate = gameAssembly + (nint)AlwaysManagerUpdateOffset;
            _gameAssembly = gameAssembly;
            _mapControllerRestartRun = gameAssembly + (nint)MapControllerRestartRunOffset;
            _saveManagerGetInstance = gameAssembly + (nint)SaveManagerGetInstanceOffset;
            _saveManagerSaveConfig = gameAssembly + (nint)SaveManagerSaveConfigOffset;
            if (!HasExpectedBytes(alwaysManagerUpdate, ExpectedAlwaysManagerUpdateBytes))
            {
                return AbortInitialization(11, alwaysManagerUpdate, updateHookCreated, minHookReady);
            }

            if (!IsAlwaysManagerReady(gameAssembly))
            {
                return AbortInitialization(12, alwaysManagerUpdate, updateHookCreated, minHookReady);
            }

            if (_installedUpdateTarget != IntPtr.Zero)
            {
                if (_installedUpdateTarget != alwaysManagerUpdate)
                {
                    return FailUninitialize(11);
                }
                int enableStatus = MH_EnableHook(alwaysManagerUpdate);
                if (enableStatus != MH_OK && enableStatus != MH_ERROR_ENABLED)
                {
                    return FailUninitialize((uint)(60 + enableStatus));
                }
                Volatile.Write(ref _installed, HookStateReady);
                return 0;
            }

            int status = MH_Initialize();
            if (status != MH_OK && status != MH_ERROR_ALREADY_INITIALIZED)
            {
                return AbortInitialization((uint)(20 + status), alwaysManagerUpdate, updateHookCreated, minHookReady);
            }
            minHookReady = true;

            IntPtr detour = (IntPtr)(delegate* unmanaged<IntPtr, IntPtr, void>)&AlwaysManagerUpdateHook;
            status = MH_CreateHook(alwaysManagerUpdate, detour, out _originalAlwaysManagerUpdate);
            if (status != MH_OK)
            {
                return AbortInitialization((uint)(40 + status), alwaysManagerUpdate, updateHookCreated, minHookReady);
            }
            updateHookCreated = true;

            status = MH_EnableHook(alwaysManagerUpdate);
            if (status != MH_OK && status != MH_ERROR_ENABLED)
            {
                return AbortInitialization((uint)(60 + status), alwaysManagerUpdate, updateHookCreated, minHookReady);
            }

            _installedUpdateTarget = alwaysManagerUpdate;
            Volatile.Write(ref _installed, HookStateReady);
            return 0;
        }
        catch
        {
            return AbortInitialization(0xE0000001, alwaysManagerUpdate, updateHookCreated, minHookReady);
        }
    }

    private static uint AbortInitialization(
        uint status,
        IntPtr alwaysManagerUpdate,
        bool updateHookCreated,
        bool minHookReady)
    {
        bool cleanupFailed = false;
        try
        {
            if (updateHookCreated && alwaysManagerUpdate != IntPtr.Zero)
            {
                int disableStatus = MH_DisableHook(alwaysManagerUpdate);
                if (disableStatus != MH_OK && disableStatus != MH_ERROR_DISABLED && disableStatus != MH_ERROR_NOT_CREATED)
                {
                    cleanupFailed = true;
                }

                int removeStatus = MH_RemoveHook(alwaysManagerUpdate);
                if (removeStatus != MH_OK && removeStatus != MH_ERROR_NOT_CREATED)
                {
                    cleanupFailed = true;
                }
            }
            if (minHookReady)
            {
                int uninitializeStatus = MH_Uninitialize();
                if (uninitializeStatus != MH_OK && uninitializeStatus != MH_ERROR_NOT_INITIALIZED)
                {
                    cleanupFailed = true;
                }
            }
        }
        catch
        {
            cleanupFailed = true;
        }

        if (cleanupFailed)
        {
            // Do not advertise a clean stopped state when a detour may still
            // be installed.  A second Initialize over that state is much more
            // dangerous than requiring the game process to be restarted.
            Volatile.Write(ref _installed, HookStateFaulted);
            return 0xE0000003;
        }

        ClearResolvedGamePointers();
        Volatile.Write(ref _installed, HookStateStopped);
        return status;
    }

    [UnmanagedCallersOnly(EntryPoint = "Uninitialize")]
    public static uint Uninitialize(IntPtr _)
    {
        while (true)
        {
            int state = Volatile.Read(ref _installed);
            if (state == HookStateStopped)
            {
                return 0;
            }
            if (state == HookStateTransition)
            {
                return 13;
            }
            if (Interlocked.CompareExchange(ref _installed, HookStateTransition, state) == state)
            {
                break;
            }
        }

        try
        {
            // NativeAOT stays resident. The trampoline must also remain valid
            // for a Unity update already inside the detour during disable.
            if (_installedUpdateTarget != IntPtr.Zero)
            {
                int status = MH_DisableHook(_installedUpdateTarget);
                if (status != MH_OK && status != MH_ERROR_DISABLED)
                {
                    return FailUninitialize((uint)(200 + status));
                }
            }

            for (int i = 0; i < 200 && Volatile.Read(ref _drainInFlight) != 0; i++)
            {
                Thread.Sleep(5);
            }
            if (Volatile.Read(ref _drainInFlight) != 0)
            {
                return FailUninitialize(251);
            }

            Interlocked.Exchange(ref _restartRunRequested, 0);
            Interlocked.Exchange(ref _pauseRequested, 0);
            Interlocked.Exchange(ref _pauseResult, 0);
            Interlocked.Exchange(ref _pauseInFlight, 0);
            Interlocked.Exchange(ref _toggleSettingRequest, 0);
            Interlocked.Exchange(ref _toggleSettingResult, 0);
            Interlocked.Exchange(ref _getSettingRequest, 0);
            Interlocked.Exchange(ref _getSettingResult, 0);
            Volatile.Write(ref _installed, HookStateStopped);
            return 0;
        }
        catch
        {
            return FailUninitialize(0xE0000002);
        }
    }

    private static uint FailUninitialize(uint status)
    {
        Volatile.Write(ref _installed, HookStateFaulted);
        return status;
    }

    [UnmanagedCallersOnly(EntryPoint = "RequestRestartRun")]
    public static uint RequestRestartRun(IntPtr _)
    {
        if (Volatile.Read(ref _installed) != HookStateReady)
        {
            return 100;
        }

        Interlocked.Exchange(ref _restartRunRequested, 1);
        return 0;
    }

    [UnmanagedCallersOnly(EntryPoint = "RequestPause")]
    public static uint RequestPause(IntPtr _)
    {
        if (Volatile.Read(ref _installed) != HookStateReady)
        {
            return 100;
        }
        if (Interlocked.CompareExchange(ref _pauseInFlight, 1, 0) != 0)
        {
            return 121;
        }

        try
        {
            Interlocked.Exchange(ref _pauseResult, 0);
            Interlocked.Exchange(ref _pauseRequested, 1);
            for (int i = 0; i < 200; i++)
            {
                int result = Volatile.Read(ref _pauseResult);
                if (result != 0)
                {
                    return (uint)(result == 1 ? 0 : result);
                }
                Thread.Sleep(5);
            }

            Interlocked.CompareExchange(ref _pauseRequested, 0, 1);
            return 120;
        }
        finally
        {
            Interlocked.Exchange(ref _pauseInFlight, 0);
        }
    }

    [UnmanagedCallersOnly(EntryPoint = "ToggleSkipChestAnimation")]
    public static uint ToggleSkipChestAnimation(IntPtr _)
    {
        return QueueToggleSetting(ToggleSettingSkipChestAnimation);
    }

    [UnmanagedCallersOnly(EntryPoint = "ToggleAutoSelectUpgrades")]
    public static uint ToggleAutoSelectUpgrades(IntPtr _)
    {
        return QueueToggleSetting(ToggleSettingAutoSelectUpgrades);
    }

    [UnmanagedCallersOnly(EntryPoint = "ToggleParticlesOpacity")]
    public static uint ToggleParticlesOpacity(IntPtr _)
    {
        return QueueToggleSetting(ToggleSettingParticlesOpacity);
    }

    [UnmanagedCallersOnly(EntryPoint = "GetSkipChestAnimation")]
    public static uint GetSkipChestAnimation(IntPtr _)
    {
        return (uint)GetSettingState(ToggleSettingSkipChestAnimation);
    }

    [UnmanagedCallersOnly(EntryPoint = "GetAutoSelectUpgrades")]
    public static uint GetAutoSelectUpgrades(IntPtr _)
    {
        return (uint)GetSettingState(ToggleSettingAutoSelectUpgrades);
    }

    [UnmanagedCallersOnly(EntryPoint = "GetParticlesOpacity")]
    public static uint GetParticlesOpacity(IntPtr _)
    {
        return (uint)GetSettingState(ToggleSettingParticlesOpacity);
    }

    [UnmanagedCallersOnly(EntryPoint = "GetHookSettings")]
    public static uint GetHookSettings(IntPtr _)
    {
        return (uint)GetSettingState(GetAllSettingsRequest);
    }

    private static int GetSettingState(int toggleKind)
    {
        if (Volatile.Read(ref _installed) != HookStateReady)
        {
            return 100;
        }

        Interlocked.Exchange(ref _getSettingResult, 0);
        Interlocked.Exchange(ref _getSettingRequest, toggleKind);

        for (int i = 0; i < 200; i++)
        {
            int result = Volatile.Read(ref _getSettingResult);
            if (result != 0)
            {
                return result;
            }

            Thread.Sleep(5);
        }

        Interlocked.CompareExchange(ref _getSettingRequest, 0, toggleKind);
        return 120;
    }

    private static int ReadSettingStateOnMainThread(int toggleKind)
    {
        if (toggleKind == GetAllSettingsRequest)
        {
            int skipChest = ReadSettingStateOnMainThread(ToggleSettingSkipChestAnimation);
            if (skipChest is not 1 and not 2)
            {
                return skipChest;
            }

            int autoLevel = ReadSettingStateOnMainThread(ToggleSettingAutoSelectUpgrades);
            if (autoLevel is not 1 and not 2)
            {
                return autoLevel;
            }

            int particlesOpacity = ReadSettingStateOnMainThread(ToggleSettingParticlesOpacity);
            if (particlesOpacity is not 1 and not 2)
            {
                return particlesOpacity;
            }

            return GetAllSettingsResponseBase
                | (skipChest == 1 ? 1 : 0)
                | (autoLevel == 1 ? 2 : 0)
                | (particlesOpacity == 1 ? 4 : 0);
        }

        IntPtr saveManager = GetSaveManagerInstance();
        if (saveManager == IntPtr.Zero)
        {
            return 130;
        }

        IntPtr config = *(IntPtr*)((byte*)saveManager + SaveManagerConfigOffset);
        if (config == IntPtr.Zero)
        {
            return 131;
        }

        if (toggleKind == ToggleSettingParticlesOpacity)
        {
            IntPtr visualsSettings = *(IntPtr*)((byte*)config + ConfigSaveFileVisualsSettingsOffset);
            if (visualsSettings == IntPtr.Zero)
            {
                return 132;
            }

            float currentOpacity = *(float*)((byte*)visualsSettings + CFVisualsSettingsParticleOpacityOffset);
            return currentOpacity <= 0.0f ? 1 : 2;
        }

        IntPtr gameSettings = *(IntPtr*)((byte*)config + ConfigSaveFileGameSettingsOffset);
        if (gameSettings == IntPtr.Zero)
        {
            return 133;
        }

        int fieldOffset = toggleKind switch
        {
            ToggleSettingSkipChestAnimation => CFGameSettingsSkipChestAnimationOffset,
            ToggleSettingAutoSelectUpgrades => CFGameSettingsAutoSelectUpgradesOffset,
            _ => 0,
        };
        if (fieldOffset == 0)
        {
            return 134;
        }

        int currentValue = *(int*)((byte*)gameSettings + fieldOffset);
        return currentValue != 0 ? 1 : 2;
    }

    [UnmanagedCallersOnly]
    private static void AlwaysManagerUpdateHook(IntPtr instance, IntPtr method)
    {
        var original = (delegate* unmanaged<IntPtr, IntPtr, void>)_originalAlwaysManagerUpdate;
        original(instance, method);
        if (Volatile.Read(ref _installed) != HookStateReady)
        {
            return;
        }
        Interlocked.Increment(ref _drainInFlight);
        try
        {
            if (Volatile.Read(ref _installed) == HookStateReady)
            {
                DrainMainThreadRequests();
            }
        }
        catch
        {
        }
        finally
        {
            Interlocked.Decrement(ref _drainInFlight);
        }
    }

    private static void DrainMainThreadRequests()
    {
        if (Interlocked.Exchange(ref _pauseRequested, 0) != 0)
        {
            int result;
            try
            {
                result = PauseGameOnMainThread();
            }
            catch
            {
                result = 139;
            }
            Interlocked.Exchange(ref _pauseResult, result);
        }

        if (Interlocked.Exchange(ref _restartRunRequested, 0) == 0)
        {
        }
        else
        {
            IntPtr restartRun = _mapControllerRestartRun;
            if (restartRun == IntPtr.Zero)
            {
                IntPtr gameAssembly = GetModuleHandleW("GameAssembly.dll");
                if (gameAssembly == IntPtr.Zero)
                {
                    return;
                }

                restartRun = gameAssembly + (nint)MapControllerRestartRunOffset;
                _mapControllerRestartRun = restartRun;
            }

            var restartRunFunc = (delegate* unmanaged<IntPtr, void>)restartRun;
            restartRunFunc(IntPtr.Zero);
        }

        int toggleRequest = Interlocked.Exchange(ref _toggleSettingRequest, 0);
        if (toggleRequest != 0)
        {
            int toggleResult = ToggleSettingOnMainThread(toggleRequest);
            Interlocked.Exchange(ref _toggleSettingResult, toggleResult);
        }

        int getRequest = Interlocked.Exchange(ref _getSettingRequest, 0);
        if (getRequest != 0)
        {
            int getResult = ReadSettingStateOnMainThread(getRequest);
            Interlocked.Exchange(ref _getSettingResult, getResult);
        }
    }

    private static int PauseGameOnMainThread()
    {
        IntPtr gameAssembly = _gameAssembly;
        if (gameAssembly == IntPtr.Zero)
        {
            return 130;
        }

        IntPtr pauseMethod = gameAssembly + (nint)PauseUiPauseOffset;
        if (!HasExpectedBytes(pauseMethod, ExpectedPauseUiPauseBytes))
        {
            return 130;
        }

        IntPtr timeFields = ReadStaticFields(gameAssembly, MyTimeTypeInfoOffset);
        if (timeFields == IntPtr.Zero)
        {
            return 131;
        }
        if (*(byte*)timeFields != 0)
        {
            return 1;
        }

        IntPtr uiFields = ReadStaticFields(gameAssembly, UiManagerTypeInfoOffset);
        if (uiFields == IntPtr.Zero)
        {
            return 131;
        }
        IntPtr uiManager = *(IntPtr*)uiFields;
        if (uiManager == IntPtr.Zero)
        {
            return 131;
        }
        IntPtr pauseUi = *(IntPtr*)((byte*)uiManager + UiManagerPauseOffset);
        if (pauseUi == IntPtr.Zero)
        {
            return 131;
        }

        var pause = (delegate* unmanaged<IntPtr, IntPtr, void>)pauseMethod;
        pause(pauseUi, IntPtr.Zero);
        return *(byte*)timeFields != 0 ? 1 : 132;
    }

    private static uint QueueToggleSetting(int toggleKind)
    {
        if (Volatile.Read(ref _installed) != HookStateReady)
        {
            return 100;
        }

        if (toggleKind == 0)
        {
            return 110;
        }

        Interlocked.Exchange(ref _toggleSettingResult, 0);
        Interlocked.Exchange(ref _toggleSettingRequest, toggleKind);

        for (int i = 0; i < 200; i++)
        {
            int result = Volatile.Read(ref _toggleSettingResult);
            if (result != 0)
            {
                return (uint)result;
            }
            Thread.Sleep(5);
        }

        Interlocked.CompareExchange(ref _toggleSettingRequest, 0, toggleKind);
        return 120;
    }

    private static int ToggleSettingOnMainThread(int toggleKind)
    {
        IntPtr saveManager = GetSaveManagerInstance();
        if (saveManager == IntPtr.Zero)
        {
            return 130;
        }

        IntPtr config = *(IntPtr*)((byte*)saveManager + SaveManagerConfigOffset);
        if (config == IntPtr.Zero)
        {
            return 131;
        }

        if (toggleKind == ToggleSettingParticlesOpacity)
        {
            IntPtr visualsSettings = *(IntPtr*)((byte*)config + ConfigSaveFileVisualsSettingsOffset);
            if (visualsSettings == IntPtr.Zero)
            {
                return 132;
            }

            float currentOpacity = *(float*)((byte*)visualsSettings + CFVisualsSettingsParticleOpacityOffset);
            bool enableParticles = currentOpacity <= 0.0f;
            float toggledOpacity = enableParticles ? ParticlesOpacityEnabledValue : ParticlesOpacityDisabledValue;
            IntPtr boxedValue = BoxSingle(toggledOpacity);
            if (boxedValue != IntPtr.Zero && TryUpdateSettingThroughCurrentSettings(toggleKind, visualsSettings, boxedValue))
            {
                SaveConfig(saveManager);
            }
            else
            {
                *(float*)((byte*)visualsSettings + CFVisualsSettingsParticleOpacityOffset) = toggledOpacity;
                SaveConfig(saveManager);
            }

            return enableParticles ? 1 : 2;
        }

        IntPtr gameSettings = *(IntPtr*)((byte*)config + ConfigSaveFileGameSettingsOffset);
        if (gameSettings == IntPtr.Zero)
        {
            return 133;
        }

        int fieldOffset = toggleKind switch
        {
            ToggleSettingSkipChestAnimation => CFGameSettingsSkipChestAnimationOffset,
            ToggleSettingAutoSelectUpgrades => CFGameSettingsAutoSelectUpgradesOffset,
            _ => 0,
        };
        if (fieldOffset == 0)
        {
            return 134;
        }

        int currentValue = *(int*)((byte*)gameSettings + fieldOffset);
        int toggledValue = currentValue == 0 ? 1 : 0;
        IntPtr boxedIntValue = BoxInt32(toggledValue);
        if (boxedIntValue != IntPtr.Zero && TryUpdateSettingThroughCurrentSettings(toggleKind, gameSettings, boxedIntValue))
        {
            SaveConfig(saveManager);
        }
        else
        {
            *(int*)((byte*)gameSettings + fieldOffset) = toggledValue;
            SaveConfig(saveManager);
        }

        return toggledValue != 0 ? 1 : 2;
    }

    private static bool TryUpdateSettingThroughCurrentSettings(int toggleKind, IntPtr settingsObject, IntPtr boxedValue)
    {
        IntPtr gameAssembly = ResolveGameAssembly();
        if (gameAssembly == IntPtr.Zero)
        {
            return false;
        }

        IntPtr currentSettings = GetCurrentSettingsInstance(gameAssembly);
        if (currentSettings == IntPtr.Zero)
        {
            return false;
        }

        IntPtr methodInfo = GetCurrentSettingsBetterUpdateCfSettingsMethodInfo(gameAssembly);
        if (methodInfo == IntPtr.Zero)
        {
            return false;
        }

        IntPtr settingName = CreateSettingNameString(toggleKind);
        if (settingName == IntPtr.Zero)
        {
            return false;
        }

        if (boxedValue == IntPtr.Zero)
        {
            return false;
        }

        IntPtr betterUpdate = _currentSettingsBetterUpdateCfSettings;
        if (betterUpdate == IntPtr.Zero)
        {
            betterUpdate = gameAssembly + (nint)CurrentSettingsBetterUpdateCfSettingsOffset;
            _currentSettingsBetterUpdateCfSettings = betterUpdate;
        }

        var betterUpdateFunc = (delegate* unmanaged<IntPtr, IntPtr, IntPtr, IntPtr, IntPtr, void>)betterUpdate;
        betterUpdateFunc(currentSettings, settingName, boxedValue, settingsObject, methodInfo);
        return true;
    }

    private static IntPtr GetCurrentSettingsInstance(IntPtr gameAssembly)
    {
        IntPtr currentSettingsStaticFields = ReadStaticFields(gameAssembly, CurrentSettingsTypeInfoOffset);
        if (currentSettingsStaticFields == IntPtr.Zero)
        {
            return IntPtr.Zero;
        }

        return *(IntPtr*)((byte*)currentSettingsStaticFields + CurrentSettingsInstanceOffset);
    }

    private static IntPtr GetCurrentSettingsBetterUpdateCfSettingsMethodInfo(IntPtr gameAssembly)
    {
        IntPtr methodInfo = _currentSettingsBetterUpdateCfSettingsMethodInfo;
        if (methodInfo != IntPtr.Zero)
        {
            return methodInfo;
        }

        IntPtr methodInfoStorage = gameAssembly + (nint)CurrentSettingsBetterUpdateCfSettingsMethodInfoOffset;
        methodInfo = *(IntPtr*)methodInfoStorage;
        _currentSettingsBetterUpdateCfSettingsMethodInfo = methodInfo;
        return methodInfo;
    }

    private static IntPtr CreateSettingNameString(int toggleKind)
    {
        ReadOnlySpan<byte> name = toggleKind switch
        {
            ToggleSettingSkipChestAnimation => "skip_chest_animation"u8,
            ToggleSettingAutoSelectUpgrades => "auto_select_upgrades"u8,
            ToggleSettingParticlesOpacity => "particle_opacity"u8,
            _ => default,
        };
        if (name.IsEmpty)
        {
            return IntPtr.Zero;
        }

        IntPtr stringNew = ResolveIl2CppExport(ref _il2CppStringNew, "il2cpp_string_new");
        if (stringNew == IntPtr.Zero)
        {
            return IntPtr.Zero;
        }

        Span<byte> nullTerminatedName = stackalloc byte[name.Length + 1];
        name.CopyTo(nullTerminatedName);
        fixed (byte* namePtr = nullTerminatedName)
        {
            var stringNewFunc = (delegate* unmanaged<byte*, IntPtr>)stringNew;
            return stringNewFunc(namePtr);
        }
    }

    private static IntPtr BoxInt32(int value)
    {
        IntPtr int32Class = GetSystemInt32Class();
        if (int32Class == IntPtr.Zero)
        {
            return IntPtr.Zero;
        }

        IntPtr valueBox = ResolveIl2CppExport(ref _il2CppValueBox, "il2cpp_value_box");
        if (valueBox == IntPtr.Zero)
        {
            return IntPtr.Zero;
        }

        int valueToBox = value;
        var valueBoxFunc = (delegate* unmanaged<IntPtr, void*, IntPtr>)valueBox;
        return valueBoxFunc(int32Class, &valueToBox);
    }

    private static IntPtr GetSystemInt32Class()
    {
        IntPtr int32Class = _systemInt32Class;
        if (int32Class != IntPtr.Zero)
        {
            return int32Class;
        }

        IntPtr getCorlib = ResolveIl2CppExport(ref _il2CppGetCorlib, "il2cpp_get_corlib");
        IntPtr classFromName = ResolveIl2CppExport(ref _il2CppClassFromName, "il2cpp_class_from_name");
        if (getCorlib == IntPtr.Zero || classFromName == IntPtr.Zero)
        {
            return IntPtr.Zero;
        }

        var getCorlibFunc = (delegate* unmanaged<IntPtr>)getCorlib;
        IntPtr corlib = getCorlibFunc();
        if (corlib == IntPtr.Zero)
        {
            return IntPtr.Zero;
        }

        ReadOnlySpan<byte> namespaceName = "System"u8;
        ReadOnlySpan<byte> className = "Int32"u8;
        Span<byte> nullTerminatedNamespace = stackalloc byte[namespaceName.Length + 1];
        Span<byte> nullTerminatedClassName = stackalloc byte[className.Length + 1];
        namespaceName.CopyTo(nullTerminatedNamespace);
        className.CopyTo(nullTerminatedClassName);

        fixed (byte* namespacePtr = nullTerminatedNamespace)
        fixed (byte* classNamePtr = nullTerminatedClassName)
        {
            var classFromNameFunc = (delegate* unmanaged<IntPtr, byte*, byte*, IntPtr>)classFromName;
            int32Class = classFromNameFunc(corlib, namespacePtr, classNamePtr);
        }

        _systemInt32Class = int32Class;
        return int32Class;
    }

    private static IntPtr BoxSingle(float value)
    {
        IntPtr singleClass = GetSystemSingleClass();
        if (singleClass == IntPtr.Zero)
        {
            return IntPtr.Zero;
        }

        IntPtr valueBox = ResolveIl2CppExport(ref _il2CppValueBox, "il2cpp_value_box");
        if (valueBox == IntPtr.Zero)
        {
            return IntPtr.Zero;
        }

        float valueToBox = value;
        var valueBoxFunc = (delegate* unmanaged<IntPtr, void*, IntPtr>)valueBox;
        return valueBoxFunc(singleClass, &valueToBox);
    }

    private static IntPtr GetSystemSingleClass()
    {
        IntPtr singleClass = _systemSingleClass;
        if (singleClass != IntPtr.Zero)
        {
            return singleClass;
        }

        IntPtr getCorlib = ResolveIl2CppExport(ref _il2CppGetCorlib, "il2cpp_get_corlib");
        IntPtr classFromName = ResolveIl2CppExport(ref _il2CppClassFromName, "il2cpp_class_from_name");
        if (getCorlib == IntPtr.Zero || classFromName == IntPtr.Zero)
        {
            return IntPtr.Zero;
        }

        var getCorlibFunc = (delegate* unmanaged<IntPtr>)getCorlib;
        IntPtr corlib = getCorlibFunc();
        if (corlib == IntPtr.Zero)
        {
            return IntPtr.Zero;
        }

        ReadOnlySpan<byte> namespaceName = "System"u8;
        ReadOnlySpan<byte> className = "Single"u8;
        Span<byte> nullTerminatedNamespace = stackalloc byte[namespaceName.Length + 1];
        Span<byte> nullTerminatedClassName = stackalloc byte[className.Length + 1];
        namespaceName.CopyTo(nullTerminatedNamespace);
        className.CopyTo(nullTerminatedClassName);

        fixed (byte* namespacePtr = nullTerminatedNamespace)
        fixed (byte* classNamePtr = nullTerminatedClassName)
        {
            var classFromNameFunc = (delegate* unmanaged<IntPtr, byte*, byte*, IntPtr>)classFromName;
            singleClass = classFromNameFunc(corlib, namespacePtr, classNamePtr);
        }

        _systemSingleClass = singleClass;
        return singleClass;
    }

    private static IntPtr GetSaveManagerInstance()
    {
        IntPtr getInstance = _saveManagerGetInstance;
        if (getInstance == IntPtr.Zero)
        {
            IntPtr gameAssembly = _gameAssembly;
            if (gameAssembly == IntPtr.Zero)
            {
                gameAssembly = GetModuleHandleW("GameAssembly.dll");
                if (gameAssembly == IntPtr.Zero)
                {
                    return IntPtr.Zero;
                }

                _gameAssembly = gameAssembly;
            }

            getInstance = gameAssembly + (nint)SaveManagerGetInstanceOffset;
            _saveManagerGetInstance = getInstance;
        }

        var getInstanceFunc = (delegate* unmanaged<IntPtr>)getInstance;
        return getInstanceFunc();
    }

    private static void SaveConfig(IntPtr saveManager)
    {
        IntPtr saveConfig = _saveManagerSaveConfig;
        if (saveConfig == IntPtr.Zero)
        {
            IntPtr gameAssembly = ResolveGameAssembly();
            if (gameAssembly == IntPtr.Zero)
            {
                return;
            }

            saveConfig = gameAssembly + (nint)SaveManagerSaveConfigOffset;
            _saveManagerSaveConfig = saveConfig;
        }

        var saveConfigFunc = (delegate* unmanaged<IntPtr, IntPtr, void>)saveConfig;
        saveConfigFunc(saveManager, IntPtr.Zero);
    }

    private static bool IsAlwaysManagerReady(IntPtr gameAssembly)
    {
        IntPtr alwaysManagerStaticFields = ReadStaticFields(gameAssembly, AlwaysManagerTypeInfoOffset);
        if (alwaysManagerStaticFields == IntPtr.Zero)
        {
            return false;
        }

        IntPtr instance = *(IntPtr*)((byte*)alwaysManagerStaticFields + AlwaysManagerInstanceOffset);
        return instance != IntPtr.Zero;
    }

    private static IntPtr ResolveGameAssembly()
    {
        IntPtr gameAssembly = _gameAssembly;
        if (gameAssembly != IntPtr.Zero)
        {
            return gameAssembly;
        }

        gameAssembly = GetModuleHandleW("GameAssembly.dll");
        if (gameAssembly != IntPtr.Zero)
        {
            _gameAssembly = gameAssembly;
        }

        return gameAssembly;
    }

    private static IntPtr ResolveIl2CppExport(ref IntPtr cachedExport, string exportName)
    {
        IntPtr export = cachedExport;
        if (export != IntPtr.Zero)
        {
            return export;
        }

        IntPtr gameAssembly = ResolveGameAssembly();
        if (gameAssembly == IntPtr.Zero)
        {
            return IntPtr.Zero;
        }

        export = GetProcAddress(gameAssembly, exportName);
        if (export != IntPtr.Zero)
        {
            cachedExport = export;
        }

        return export;
    }

    private static void ClearResolvedGamePointers()
    {
        _gameAssembly = IntPtr.Zero;
        _mapControllerRestartRun = IntPtr.Zero;
        _saveManagerGetInstance = IntPtr.Zero;
        _saveManagerSaveConfig = IntPtr.Zero;
        _currentSettingsBetterUpdateCfSettings = IntPtr.Zero;
        _currentSettingsBetterUpdateCfSettingsMethodInfo = IntPtr.Zero;
        _il2CppStringNew = IntPtr.Zero;
        _il2CppValueBox = IntPtr.Zero;
        _il2CppGetCorlib = IntPtr.Zero;
        _il2CppClassFromName = IntPtr.Zero;
        _systemInt32Class = IntPtr.Zero;
        _systemSingleClass = IntPtr.Zero;
    }

    private static IntPtr ReadStaticFields(IntPtr gameAssembly, nuint typeInfoOffset)
    {
        IntPtr typeInfoAddress = gameAssembly + (nint)typeInfoOffset;
        IntPtr classPtr = *(IntPtr*)typeInfoAddress;
        if (classPtr == IntPtr.Zero)
        {
            return IntPtr.Zero;
        }

        return *(IntPtr*)((byte*)classPtr + ClassStaticFieldsOffset);
    }

    private static bool HasExpectedBytes(IntPtr address, byte[] expectedBytes)
    {
        byte* p = (byte*)address;
        for (int i = 0; i < expectedBytes.Length; i++)
        {
            if (p[i] != expectedBytes[i])
            {
                return false;
            }
        }

        return true;
    }

    [DllImport("kernel32.dll", ExactSpelling = true, CharSet = CharSet.Unicode)]
    private static extern IntPtr GetModuleHandleW(string lpModuleName);

    [DllImport("kernel32.dll", ExactSpelling = true, CharSet = CharSet.Ansi)]
    private static extern IntPtr GetProcAddress(IntPtr hModule, string lpProcName);

    [DllImport("MinHook.x64.dll", ExactSpelling = true)]
    private static extern int MH_Initialize();

    [DllImport("MinHook.x64.dll", ExactSpelling = true)]
    private static extern int MH_Uninitialize();

    [DllImport("MinHook.x64.dll", ExactSpelling = true)]
    private static extern int MH_CreateHook(
        IntPtr pTarget,
        IntPtr pDetour,
        out IntPtr ppOriginal);

    [DllImport("MinHook.x64.dll", ExactSpelling = true)]
    private static extern int MH_EnableHook(IntPtr pTarget);

    [DllImport("MinHook.x64.dll", ExactSpelling = true)]
    private static extern int MH_DisableHook(IntPtr pTarget);

    [DllImport("MinHook.x64.dll", ExactSpelling = true)]
    private static extern int MH_RemoveHook(IntPtr pTarget);
}
