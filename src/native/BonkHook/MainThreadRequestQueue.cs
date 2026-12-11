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
        public int Result { get; set; }
    }

    private readonly object _gate = new();
    private Request? _pending;

    public uint Submit(GameRequestKind kind, int setting = 0, int timeoutMs = 1000)
    {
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

            var request = new Request(kind, setting);
            Volatile.Write(ref _pending, request);
            long deadline = Environment.TickCount64 + timeoutMs;
            while (request.Result == 0)
            {
                long remaining = deadline - Environment.TickCount64;
                if (remaining <= 0)
                {
                    // Unity may still be running a claimed request. Keep the
                    // slot occupied and keep its eventual result private.
                    if (request.Started)
                    {
                        return 123;
                    }
                    Volatile.Write(ref _pending, null);
                    return 120;
                }
                Monitor.Wait(_gate, (int)remaining);
            }
            return (uint)request.Result;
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
                request.Result = result != 0 ? result : 139;
                Volatile.Write(ref _pending, null);
                Monitor.PulseAll(_gate);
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
            Monitor.PulseAll(_gate);
        }
    }
}
