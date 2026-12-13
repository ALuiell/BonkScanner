using BonkHook;

static void Check(bool condition, string failure)
{
    if (!condition)
    {
        throw new InvalidOperationException(failure);
    }
}

using var queued = new ManualResetEventSlim();
using var release = new ManualResetEventSlim();
using var entered = new ManualResetEventSlim();
var queue = new MainThreadRequestQueue(() =>
{
    queued.Set();
    return true;
});

// An expired, unclaimed request must never change the game.
Check(queue.Submit(GameRequestKind.ToggleSetting, 1, timeoutMs: 10) == 120, "Expected a canceled timeout.");
Check(!queue.RunNext((_, _) => throw new Exception("Canceled request ran.")), "Canceled request remained pending.");

// Hold a claimed action until its caller times out. A new request must
// receive a busy response, even if both actions would toggle the same setting.
queued.Reset();
Task<uint> first = Task.Factory.StartNew(
    () => queue.Submit(GameRequestKind.ToggleSetting, 1, timeoutMs: 1000),
    CancellationToken.None, TaskCreationOptions.LongRunning, TaskScheduler.Default);
Check(queued.Wait(5000), "First request never entered the queue.");
Task runner = Task.Factory.StartNew(() =>
{
    Check(SpinWait.SpinUntil(() => queue.RunNext((kind, setting) =>
    {
        Check(kind == GameRequestKind.ToggleSetting && setting == 1, "Unexpected first request.");
        entered.Set();
        Check(release.Wait(5000), "First action was never released.");
        return 1;
    }), 5000), "First request never ran.");
}, CancellationToken.None, TaskCreationOptions.LongRunning, TaskScheduler.Default);
try
{
    Check(entered.Wait(5000), "Unity did not claim the first request.");
    Check(await first.WaitAsync(TimeSpan.FromSeconds(5)) == 123, "Expected the claimed timeout status.");
    Check(queue.Submit(GameRequestKind.ToggleSetting, 1) == 121, "A second caller shared a pending request.");
}
finally
{
    release.Set();
}
await runner.WaitAsync(TimeSpan.FromSeconds(5));

// A request after completion gets its own result and action.
queued.Reset();
Task<uint> next = Task.Run(() => queue.Submit(GameRequestKind.ReadSetting, 2, timeoutMs: 5000));
Check(queued.Wait(5000), "Next request never entered the queue.");
Check(SpinWait.SpinUntil(() => queue.RunNext((kind, setting) =>
{
    Check(kind == GameRequestKind.ReadSetting && setting == 2, "Unexpected follow-up request.");
    return 2;
}), 5000), "Follow-up request never ran.");
Check(await next.WaitAsync(TimeSpan.FromSeconds(5)) == 2, "Follow-up client received a stale result.");

// Disable can cancel a queued action without running it or leaving a busy slot.
queued.Reset();
Task<uint> canceled = Task.Run(() => queue.Submit(GameRequestKind.Pause, timeoutMs: 5000));
Check(queued.Wait(5000), "Pause request never entered the queue.");
queue.CancelQueued();
Check(await canceled.WaitAsync(TimeSpan.FromSeconds(5)) == 100, "Disabling did not cancel the queued pause.");
Check(!queue.RunNext((_, _) => 1), "Canceled pause reached the game callback.");
Console.WriteLine("Native queue: unclaimed timeout, claimed timeout, busy response, isolated results, and cancel passed.");

// Exercise the production queue with concurrent callers and a single simulated
// game thread. Only "busy" means we can safely offer the same test job again.
const int callers = 4;
const int jobsPerCaller = 1000;
var stress = new MainThreadRequestQueue(() => true);
using var deadline = new CancellationTokenSource(TimeSpan.FromSeconds(30));
var seen = new HashSet<int>();
var clients = Enumerable.Range(0, callers).Select(id => Task.Factory.StartNew(() =>
{
    for (int n = 0; n < jobsPerCaller; n++)
    {
        int token = 1000 + id * jobsPerCaller + n;
        uint result;
        do
        {
            deadline.Token.ThrowIfCancellationRequested();
            result = stress.Submit(GameRequestKind.ReadSetting, token, timeoutMs: 5000);
            if (result == 121) Thread.Yield();
        } while (result == 121);
        Check(result == token, $"Request {token} received {result}.");
    }
}, deadline.Token, TaskCreationOptions.LongRunning, TaskScheduler.Default)).ToArray();

Task allClients = Task.WhenAll(clients);
while (!allClients.IsCompleted)
{
    deadline.Token.ThrowIfCancellationRequested();
    if (!stress.RunNext((_, token) => seen.Add(token) ? token : 139)) Thread.Yield();
}
await allClients;
Check(seen.Count == callers * jobsPerCaller, "Unexpected callback count.");
Check(!stress.RunNext((_, _) => 139), "Unexpected pending callback.");
Console.WriteLine($"Native queue: {seen.Count} distinct requests across {callers} callers passed.");
