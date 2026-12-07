using System.Runtime.CompilerServices;
using System.Text.Json;
using Microsoft.AspNetCore.SignalR;

namespace SwarmDownload.Server.Rooms;

public interface IRoomClient
{
    Task RoomChanged(RoomSnapshot room);
    Task PeerSignal(Guid from, string kind, JsonElement payload);
}

internal sealed record JoinedRoom(Guid ParticipantId, RoomSnapshot Room, IceAccess Ice, string ResumeProof,
    DiagnosticIds Diagnostics);

internal sealed class RoomHub(RoomCoordinator coordinator, RoomAccess access, RoomRecoveryScheduler recoveryScheduler,
    RoomDiagnostics diagnostics, ILogger<RoomHub> log)
    : Hub<IRoomClient>
{
    private const string MemberKey = "room-member";
    private CancellationToken Cancellation => Context.ConnectionAborted;

    public Task<JoinedRoom> Create(string name, string key, string? reference) => Reply(async () =>
    {
        EnsureOutsideRoom();
        access.CheckOwnerKey(key);
        return await Enter(await coordinator.Create(Context.ConnectionId, name, reference, Cancellation));
    });

    public Task<JoinedRoom> Join(Guid invitation, string name) => Reply(async () =>
    {
        EnsureOutsideRoom();
        return await Enter(await coordinator.Join(invitation, Context.ConnectionId, name, Cancellation));
    });

    public Task<JoinedRoom> Resume(Guid room, Guid participant, string name, string slot, string proof, Guid[] peers,
        bool sourceVerified, WorkRecovery? recovery) => Reply(async () =>
    {
        EnsureOutsideRoom();
        access.CheckResumeProof(room, participant, slot, proof);
        var admission = await coordinator.Resume(room, participant, name, slot, Context.ConnectionId, peers,
            sourceVerified, recovery, Cancellation);
        if (admission.RecoveryDeadline is { } deadline)
            recoveryScheduler.Schedule(room, deadline);
        return await Enter(admission);
    });

    public Task<SourceLayout> SelectSource(long size, string firstHash) => Reply(async () =>
    {
        var update = await coordinator.SelectSource(Member, size, firstHash, Cancellation);
        await Broadcast(update);
        return update.Room.Source!;
    });

    public Task VerifySource(long size, string firstHash, string? controlHash) => Reply(async () =>
        await Broadcast(await coordinator.VerifySource(Member, size, firstHash, controlHash, Cancellation)));

    public Task BeginWork(long[] saved, double speed) => Reply(async () =>
        await Broadcast(await coordinator.BeginWork(Member, saved, speed, Cancellation)));

    public Task SetSourceAvailability(bool available, double speed) => Reply(async () =>
        await Broadcast(await coordinator.SetSourceAvailability(Member, available, speed, Cancellation)));

    public Task RejectBlock(long index, Guid? unstartedLease) => Reply(async () =>
        await Broadcast(await coordinator.RejectBlock(Member, index, unstartedLease, Cancellation)));

    public Task<RoomSnapshot> CommitHttpBlock(Guid lease, long index, double speed) => Reply(async () =>
    {
        var update = await coordinator.CommitHttp(Member, lease, index, speed, Cancellation);
        await Broadcast(update);
        return update.Room;
    });

    public Task CommitPeerBlock(long index) => Reply(() => coordinator.CommitPeer(Member, index, Cancellation));

    public Task EndWork(Guid lease) => Reply(async () =>
        await Broadcast(await coordinator.EndWork(Member, lease, Cancellation)));

    public Task CancelWork() => Reply(async () =>
        await Broadcast(await coordinator.CancelWork(Member, Cancellation)));

    public Task ReportDigest(string sha256) => Reply(async () =>
        await Broadcast(await coordinator.ReportDigest(Member, sha256, Cancellation)));

    public void ReportDownloadError(string stage, string code)
    {
        if (stage is not ("preflight" or "checking-source" or "downloading" or "saving") ||
            code is not ("SOURCE_ACCESS" or "SOURCE_CHECK_FAILED" or "STORAGE_CHECK_FAILED" or
                "BLOCK_INTEGRITY" or "TRANSFER_FAILED" or "SAVE_FAILED"))
            throw new HubException("Неизвестный диагностический код.");
        diagnostics.ClientFailure(Member, stage, code);
    }

    public Task Signal(Guid to, string kind, JsonElement payload) => Reply(async () =>
    {
        var member = Member;
        if (kind is not ("offer" or "answer" or "ice") || payload.ValueKind != JsonValueKind.Object)
            throw new RoomException("Некорректный сигнал WebRTC.");
        string target = await coordinator.SignalTarget(member, to, Cancellation);
        await Clients.Client(target).PeerSignal(member.Participant.Id, kind, payload);
    });

    public override async Task OnDisconnectedAsync(Exception? exception)
    {
        try
        {
            if (Context.Items.TryGetValue(MemberKey, out var entry) &&
                await coordinator.Leave((Membership)entry!) is { } update)
                await Broadcast(update);
        }
        catch (Exception) { LogOperationFailure(nameof(OnDisconnectedAsync)); }
        finally { await base.OnDisconnectedAsync(exception); }
    }

    private async Task<JoinedRoom> Enter(Admission admission)
    {
        Context.Items[MemberKey] = admission.Member;
        var ice = access.GetIceAccess(admission.Member.Participant.Id);
        await Broadcast(admission.Update);
        return new JoinedRoom(admission.Member.Participant.Id, admission.Update.Room, ice,
            access.ResumeProof(admission.Member.RoomId, admission.Member.Participant.Id, admission.Member.Participant.Slot),
            RoomDiagnostics.Identify(admission.Member));
    }

    private Membership Member => Context.Items.TryGetValue(MemberKey, out var entry)
        ? (Membership)entry! : throw new RoomException("Войдите в комнату.");

    private void EnsureOutsideRoom()
    {
        if (Context.Items.ContainsKey(MemberKey))
            throw new RoomException("Это соединение уже находится в комнате.");
        access.CheckIceSettings();
    }

    private Task Broadcast(RoomUpdate update) => Clients.Clients(update.Connections).RoomChanged(update.Room);

    private async Task<T> Reply<T>(Func<Task<T>> action, [CallerMemberName] string operation = "")
    {
        try { return await action(); }
        catch (RoomException error) { throw new HubException(error.Message); }
        catch (OperationCanceledException) when (Cancellation.IsCancellationRequested) { throw; }
        catch (Exception) { LogOperationFailure(operation); throw; }
    }

    private async Task Reply(Func<Task> action, [CallerMemberName] string operation = "")
    {
        try { await action(); }
        catch (RoomException error) { throw new HubException(error.Message); }
        catch (OperationCanceledException) when (Cancellation.IsCancellationRequested) { throw; }
        catch (Exception) { LogOperationFailure(operation); throw; }
    }

    private void LogOperationFailure(string operation)
    {
        var ids = Context.Items.TryGetValue(MemberKey, out var entry) ? RoomDiagnostics.Identify((Membership)entry!) : null;
        log.LogError("{Event} during {Operation} in room {DiagnosticRoomId}, participant {DiagnosticParticipantId}",
            "RoomOperationFailed", operation, ids?.RoomId, ids?.ParticipantId);
    }
}
