using Microsoft.AspNetCore.SignalR;

namespace SwarmDownload.Server.Rooms;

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
