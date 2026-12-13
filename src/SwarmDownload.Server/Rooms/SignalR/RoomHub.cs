using System.Runtime.CompilerServices;
using System.Text.Json;
using Microsoft.AspNetCore.SignalR;
using SwarmDownload.Application.Ice;
using SwarmDownload.Application.Rooms;
using SwarmDownload.Application.Rooms.Admissions;
using SwarmDownload.Application.Rooms.Diagnostics;
using SwarmDownload.Application.Rooms.State;
using SwarmDownload.Domain.Rooms;
using SwarmDownload.Domain.Rooms.Work;
using SwarmDownload.Server.Rooms.Access;
using SwarmDownload.Server.Rooms.Diagnostics;

namespace SwarmDownload.Server.Rooms.SignalR;

/// <summary>
/// Routes SignalR calls to room operations, associates each connection with its membership, and
/// forwards updates and WebRTC signaling.
/// </summary>
internal sealed class RoomHub(RoomCoordinator coordinator, RoomAccess access, IIceAccessProvider iceAccess,
    RoomRecoveryScheduler recoveryScheduler, IRoomDiagnostics diagnostics, ILogger<RoomHub> log)
    : Hub<IRoomClient>
{
    private const string MemberKey = "room-member";
    private CancellationToken Cancellation => Context.ConnectionAborted;

    /// <summary>Creates a room after checking the owner key.</summary>
    public Task<JoinedRoom> Create(string name, string key, string? reference) => Reply(async () =>
    {
        EnsureOutsideRoom();
        access.CheckOwnerKey(key);
        return await Enter(await coordinator.Create(Context.ConnectionId, name, reference, Cancellation));
    });

    /// <summary>Joins an existing room using its invitation ID.</summary>
    public Task<JoinedRoom> Join(Guid invitation, string name) => Reply(async () =>
    {
        EnsureOutsideRoom();
        return await Enter(await coordinator.Join(invitation, Context.ConnectionId, name, Cancellation));
    });

    /// <summary>Verifies the recovery proof and restores the participant's room membership and work.</summary>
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

    /// <summary>Selects the room's source and returns the layout participants must verify.</summary>
    public Task<SourceLayout> SelectSource(long size, string firstHash) => Reply(async () =>
    {
        var update = await coordinator.SelectSource(Member, size, firstHash, Cancellation);
        await Broadcast(update);
        return update.Room.Source!;
    });

    /// <summary>Checks the participant's source against the room's file size and block hashes.</summary>
    public Task VerifySource(long size, string firstHash, string? controlHash) => Reply(async () =>
        await Broadcast(await coordinator.VerifySource(Member, size, firstHash, controlHash, Cancellation)));

    /// <summary>Starts download work using the participant's saved blocks and estimated speed.</summary>
    public Task BeginWork(long[] saved, double speed) => Reply(async () =>
        await Broadcast(await coordinator.BeginWork(Member, saved, speed, Cancellation)));

    /// <summary>Updates whether the participant can download HTTP ranges and at what speed.</summary>
    public Task SetSourceAvailability(bool available, double speed) => Reply(async () =>
        await Broadcast(await coordinator.SetSourceAvailability(Member, available, speed, Cancellation)));

    /// <summary>Reports a rejected block so the coordinator can revise the participant's work.</summary>
    public Task RejectBlock(long index, Guid? unstartedLease) => Reply(async () =>
        await Broadcast(await coordinator.RejectBlock(Member, index, unstartedLease, Cancellation)));

    /// <summary>Records an HTTP block against its lease and returns the updated room snapshot.</summary>
    public Task<RoomSnapshot> CommitHttpBlock(Guid lease, long index, double speed) => Reply(async () =>
    {
        var update = await coordinator.CommitHttp(Member, lease, index, speed, Cancellation);
        await Broadcast(update);
        return update.Room;
    });

    /// <summary>Records a block received from another participant.</summary>
    public Task CommitPeerBlock(long index) => Reply(() => coordinator.CommitPeer(Member, index, Cancellation));

    /// <summary>Ends the specified HTTP lease and broadcasts the updated room state.</summary>
    public Task EndWork(Guid lease) => Reply(async () =>
        await Broadcast(await coordinator.EndWork(Member, lease, Cancellation)));

    /// <summary>Cancels the participant's current download work.</summary>
    public Task CancelWork() => Reply(async () =>
        await Broadcast(await coordinator.CancelWork(Member, Cancellation)));

    /// <summary>Publishes the receiving browser's current copy and active inputs.</summary>
    public Task ReportProgress(CopyProgress progress) => Reply(async () =>
        await Broadcast(await coordinator.ReportProgress(Member, progress, Cancellation)));

    /// <summary>Reports the completed file's SHA-256 for comparison.</summary>
    public Task ReportDigest(string sha256) => Reply(async () =>
        await Broadcast(await coordinator.ReportDigest(Member, sha256, Cancellation)));

    /// <summary>Records a client failure after validating its stage and diagnostic code.</summary>
    public void ReportDownloadError(string stage, string code)
    {
        if (stage is not ("preflight" or "checking-source" or "downloading" or "saving") ||
            code is not ("SOURCE_ACCESS" or "SOURCE_CHECK_FAILED" or "STORAGE_CHECK_FAILED" or
                "BLOCK_INTEGRITY" or "TRANSFER_FAILED" or "SAVE_FAILED"))
            throw new HubException("Неизвестный диагностический код.");
        diagnostics.ClientFailure(Member, stage, code);
    }

    /// <summary>Forwards a validated WebRTC signal to a participant in the same room.</summary>
    public Task Signal(Guid to, string kind, JsonElement payload) => Reply(async () =>
    {
        var member = Member;
        if (kind is not ("offer" or "answer" or "ice") || payload.ValueKind != JsonValueKind.Object)
            throw new RoomException("Некорректный сигнал WebRTC.");
        string target = await coordinator.SignalTarget(member, to, Cancellation);
        await Clients.Client(target).PeerSignal(member.Participant.Id, kind, payload);
    });

    /// <summary>Removes the disconnected membership and notifies the remaining participants.</summary>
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

    /// <summary>Binds the membership to the connection and returns the room and ICE settings.</summary>
    private async Task<JoinedRoom> Enter(Admission admission)
    {
        // Later invocations use the server-side membership bound to this SignalR connection.
        Context.Items[MemberKey] = admission.Member;
        var ice = iceAccess.GetAccess(admission.Member.Participant.Id);
        await Broadcast(admission.Update);
        return new JoinedRoom(admission.Member.Participant.Id, admission.Update.Room, ice,
            access.ResumeProof(admission.Member.RoomId, admission.Member.Participant.Id, admission.Member.Participant.Slot),
            RoomDiagnostics.Identify(admission.Member));
    }

    private Membership Member => Context.Items.TryGetValue(MemberKey, out var entry)
        ? (Membership)entry! : throw new RoomException("Войдите в комнату.");

    /// <summary>Checks that the connection can enter a room and that ICE is configured for the selected policy.</summary>
    private void EnsureOutsideRoom()
    {
        if (Context.Items.ContainsKey(MemberKey))
            throw new RoomException("Это соединение уже находится в комнате.");
        iceAccess.ValidateSettings();
    }

    /// <summary>Sends the room snapshot to the connections listed in the update.</summary>
    private Task Broadcast(RoomUpdate update) => Clients.Clients(update.Connections).RoomChanged(update.Room);

    /// <summary>Runs a command that returns a value and translates room errors for SignalR.</summary>
    private async Task<T> Reply<T>(Func<Task<T>> action, [CallerMemberName] string operation = "")
    {
        try { return await action(); }
        catch (RoomException error) { throw new HubException(error.Message); }
        catch (OperationCanceledException) when (Cancellation.IsCancellationRequested) { throw; }
        catch (Exception) { LogOperationFailure(operation); throw; }
    }

    /// <summary>Runs a command with no return value and translates room errors for SignalR.</summary>
    private async Task Reply(Func<Task> action, [CallerMemberName] string operation = "")
    {
        try { await action(); }
        catch (RoomException error) { throw new HubException(error.Message); }
        catch (OperationCanceledException) when (Cancellation.IsCancellationRequested) { throw; }
        catch (Exception) { LogOperationFailure(operation); throw; }
    }

    /// <summary>Logs a failed operation with the available room and participant correlation IDs.</summary>
    private void LogOperationFailure(string operation)
    {
        var ids = Context.Items.TryGetValue(MemberKey, out var entry) ? RoomDiagnostics.Identify((Membership)entry!) : null;
        log.LogError("{Event} during {Operation} in room {DiagnosticRoomId}, participant {DiagnosticParticipantId}",
            "RoomOperationFailed", operation, ids?.RoomId, ids?.ParticipantId);
    }
}
