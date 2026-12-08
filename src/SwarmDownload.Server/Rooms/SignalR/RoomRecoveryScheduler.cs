using Microsoft.AspNetCore.SignalR;
using SwarmDownload.Application.Rooms;
using SwarmDownload.Server.Rooms.Diagnostics;

namespace SwarmDownload.Server.Rooms.SignalR;

/// <summary>
/// Calls the coordinator at the recovery deadline and broadcasts any room update produced when the
/// recovery window closes.
/// </summary>
internal sealed class RoomRecoveryScheduler(RoomCoordinator coordinator, IHubContext<RoomHub, IRoomClient> hub,
    TimeProvider clock, IHostApplicationLifetime lifetime, ILogger<RoomRecoveryScheduler> log)
{
    public void Schedule(Guid room, DateTimeOffset deadline) => _ = FinishAtDeadline(room, deadline);

    private async Task FinishAtDeadline(Guid room, DateTimeOffset deadline)
    {
        var cancellation = lifetime.ApplicationStopping;
        try
        {
            var delay = deadline - clock.GetUtcNow();
            if (delay > TimeSpan.Zero)
                await Task.Delay(delay, clock, cancellation);
            // The coordinator discards the timer if peers have already completed this recovery.
            if (await coordinator.FinishRecovery(room, deadline, cancellation) is { } update)
                await hub.Clients.Clients(update.Connections).RoomChanged(update.Room);
        }
        catch (OperationCanceledException) when (cancellation.IsCancellationRequested) { }
        catch (Exception)
        {
            log.LogError("{Event} in room {DiagnosticRoomId}", "RoomRecoveryFailed", RoomDiagnostics.RoomId(room));
        }
    }
}
