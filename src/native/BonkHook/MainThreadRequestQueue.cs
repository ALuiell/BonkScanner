using System;
using System.Threading;

namespace BonkHook;

internal enum GameRequestKind
{
    Pause,
    ToggleSetting,
    ReadSetting,
}

internal sealed class MainThreadRequestQueue(Func<bool> isReady)
{
    private sealed class Request(GameRequestKind kind, int setting)
    {
        public GameRequestKind Kind { get; } = kind;
        public int Setting { get; } = setting;
        public bool Started { get; set; }
        public volatile int Result;
    }

    private readonly object _gate = new();
    private Request? _pending;

    public uint Submit(GameRequestKind kind, int setting = 0, int timeoutMs = 1000)
    {
        Request request;
        lock (_gate)
        {
            if (!isReady())
            {
                return 100;
            }
            if (_pending is not null)
            {
                return 121;
            }

            request = new Request(kind, setting);
            Volatile.Write(ref _pending, request);
        }

        // Monitor.Wait retains wait handles on short-lived external callers
        // in the shipped NativeAOT runtime. Only the submitting worker sleeps.
        // Unity never waits here and the callback publishes a per-request result.
        long deadline = Environment.TickCount64 + timeoutMs;
        while (request.Result == 0 && Environment.TickCount64 < deadline)
        {
            Thread.Sleep(1);
        }
        if (request.Result != 0)
        {
            return (uint)request.Result;
        }
        lock (_gate)
        {
            // Completion or cancellation can win the race with the timeout.
            if (request.Result != 0)
            {
                return (uint)request.Result;
            }
            if (request.Started)
            {
                // Keep a claimed request in its slot until its callback ends.
                return 123;
            }
            Volatile.Write(ref _pending, null);
            return 120;
        }
    }

    public bool RunNext(Func<GameRequestKind, int, int> execute)
    {
        if (Volatile.Read(ref _pending) is null)
        {
            return false;
        }
        Request request;
        lock (_gate)
        {
            if (!isReady() || _pending is null || _pending.Started)
            {
                return false;
            }
            request = _pending;
            request.Started = true;
        }

        int result = 139;
        try
        {
            result = execute(request.Kind, request.Setting);
        }
        catch
        {
            // Convert a failed callback to its own operation result.
        }
        finally
        {
            lock (_gate)
            {
                Volatile.Write(ref _pending, null);
                request.Result = result != 0 ? result : 139;
            }
        }
        return true;
    }

    public void CancelQueued()
    {
        lock (_gate)
        {
            if (_pending is null || _pending.Started)
            {
                return;
            }
            _pending.Result = 100;
            Volatile.Write(ref _pending, null);
        }
    }
}
