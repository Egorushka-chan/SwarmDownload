using System.Security.Cryptography;
using SwarmDownload.Application.Rooms.Admissions;
using SwarmDownload.Application.Rooms.Diagnostics;
using SwarmDownload.Application.Rooms.Persistence;
using SwarmDownload.Application.Rooms.State;
using SwarmDownload.Domain.Rooms;
using SwarmDownload.Domain.Rooms.Work;
using SwarmDownload.Domain.Scheduling;

namespace SwarmDownload.Application.Rooms;

/// <summary>
/// Serializes room operations and coordinates admission, source verification, download work,
/// recovery, and persistence.
/// </summary>
public sealed class RoomCoordinator(IRoomStore store, TimeProvider clock, IRangePlanningStrategy strategy,
    IRoomDiagnostics diagnostics)
{
    private readonly Dictionary<Guid, ActiveRoom> active = [];
    // Keep room transitions and their writes in order across concurrent connections.
    private readonly SemaphoreSlim gate = new(1);

    private ActiveRoom Activate(StoredRoom data)
    {
        var journal = new RangeRecoveryJournal(
            (lease, previous, first, end) => diagnostics.Reassigned(data.Id, lease, previous, first, end),
            lease => diagnostics.Continued(data.Id, lease));
        var room = new ActiveRoom(data, new RoomWork(strategy, journal), journal);
        active.Add(data.Id, room);
        return room;
    }

    public async Task<Admission> Create(string connectionId, string name, string? reference, CancellationToken cancellation)
    {
        name = CheckName(name);
        reference = string.IsNullOrWhiteSpace(reference) ? null : CheckHash(reference.Trim());
        await gate.WaitAsync(cancellation);
        try
        {
            var data = new StoredRoom(Guid.NewGuid(), reference, null, null);
            await store.Add(data, cancellation);
            var admission = AddMember(Activate(data), connectionId, name);
            diagnostics.Participant("RoomCreated", admission.Member);
            return admission;
        }
        finally { gate.Release(); }
    }

    public async Task<Admission> Join(Guid id, string connectionId, string name, CancellationToken cancellation)
    {
        name = CheckName(name);
        await gate.WaitAsync(cancellation);
        try
        {
            var room = await OpenRoom(id, cancellation);

            if (room.Members.Count + room.Returning.Count >= 3)
                throw new RoomException("В комнате уже три участника.");

            var admission = AddMember(room, connectionId, name);
            diagnostics.Participant("ParticipantJoined", admission.Member);
            return admission;
        }
        finally { gate.Release(); }
    }

    public async Task<Admission> Resume(Guid roomId, Guid id, string name, string slot, string connectionId,
        Guid[] peers, bool sourceVerified, WorkRecovery? recovery, CancellationToken cancellation)
    {
        name = CheckName(name);
        if (peers.Length > 2 || peers.Contains(id))
            throw new RoomException("Некорректный список участников восстановления.");
        await gate.WaitAsync(cancellation);
        try
        {
            bool wasActive = active.ContainsKey(roomId);
            var room = await OpenRoom(roomId, cancellation);
            var existing = room.Members.FindIndex(entry => entry.Participant.Id == id);
            if (existing < 0 && room.Members.Count >= 3)
                throw new RoomException("В комнате уже три участника.");
            DateTimeOffset? deadline = null;
            // On a cold resume, reserve time for peers to report any HTTP work still in flight.
            if (!wasActive && peers.Length > 0)
            {
                room.Returning.UnionWith(peers);
                deadline = clock.GetUtcNow().AddSeconds(30);
                room.RecoveryDeadline = deadline;
            }
            room.Work.PlanningPaused = true;
            try
            {
                var previous = existing < 0 ? null : room.Members[existing];
                var source = room.Data.Source;
                var digest = recovery?.Digest is { } reported ? CheckHash(reported) : null;
                if (room.Data.Reference is { } reference && digest is not null && reference != digest)
                    throw new RoomException("Failed · SHA-256 файла не совпадает с эталоном.");
                bool verified = sourceVerified && source is { Complete: true };
                if (recovery is not null && !verified)
                    throw new RoomException("Сначала проверьте источник.");
                if (previous is not null)
                    room.Work.Leave(id, source);
                if (recovery is not null)
                    room.Work.Restore(id, source!, recovery);
                bool slotTaken = room.Members.Any(entry => entry.Participant.Id != id && entry.Participant.Slot == slot);
                var participant = new Participant(id, name, slotTaken ? FreeSlot(room) : slot, verified, digest);
                var member = new Membership(roomId, participant, connectionId);
                if (existing < 0) room.Members.Add(member);
                else room.Members[existing] = member;
                room.Returning.Remove(id);
                CompleteRecovery(room);
                room.Revision++;
                diagnostics.Participant("ParticipantResumed", member);
                return new Admission(member, Snapshot(room), deadline);
            }
            catch
            {
                CompleteRecovery(room);
                throw;
            }
        }
        finally { gate.Release(); }
    }

    public async Task<RoomUpdate?> FinishRecovery(Guid id, DateTimeOffset deadline, CancellationToken cancellation)
    {
        await gate.WaitAsync(cancellation);
        try
        {
            if (!active.TryGetValue(id, out var room) || room.RecoveryDeadline != deadline)
                return null;
            room.Returning.Clear();
            CompleteRecovery(room);
            room.Revision++;
            return Snapshot(room);
        }
        finally { gate.Release(); }
    }

    private async Task<ActiveRoom> OpenRoom(Guid id, CancellationToken cancellation)
    {
        if (active.TryGetValue(id, out var room)) return room;
        var data = await store.Find(id, cancellation);
        if (data is null || data.ExpiresAt <= clock.GetUtcNow().UtcDateTime)
            throw new RoomException("Приглашение недействительно или истекло.");
        // Admission cancels the persisted empty-room countdown.
        data = data with { ExpiresAt = null };
        await store.Save(data, cancellation);
        return Activate(data);
    }

    private static void CompleteRecovery(ActiveRoom room)
    {
        if (room.Returning.Count > 0) return;
        room.RecoveryDeadline = null;
        room.Work.ContinuePlanning(room.Data.Source);
    }

    public async Task<RoomUpdate> SelectSource(Membership member, long size, string firstHash, CancellationToken cancellation)
    {
        firstHash = CheckHash(firstHash);
        if (size is < 1 or > 9_007_199_254_740_991L)
            throw new RoomException("Некорректный размер файла.");

        await gate.WaitAsync(cancellation);
        try
        {
            var room = GetRoom(member);
            if (room.Data.Source is { } source)
            {
                if (source.Size != size || source.FirstSha256 != firstHash)
                    throw new RoomException("Failed · Размер или SHA-256 первого блока не совпадает.");
                return Snapshot(room);
            }

            if (member.Participant.Slot != "A")
                throw new RoomException("Дождитесь проверки источника участником A.");

            // Block zero is always checked. Pin a second block for every later verification.
            long lastBlock = (size - 1) / SourceLayout.BlockSize;
            long? control = lastBlock == 0 ? null : 1L + RandomNumberGenerator.GetInt32((int)lastBlock);
            if (control is null && room.Data.Reference is { } reference && firstHash != reference)
                throw new RoomException("Failed · SHA-256 файла не совпадает с эталоном.");

            var data = room.Data with { Source = new SourceLayout(size, firstHash, control, null) };
            await store.Save(data, cancellation);
            room.Data = data;
            room.Revision++;
            return Snapshot(room);
        }
        finally { gate.Release(); }
    }

    public async Task<RoomUpdate> VerifySource(Membership member, long size, string firstHash, string? controlHash,
        CancellationToken cancellation)
    {
        firstHash = CheckHash(firstHash);
        controlHash = controlHash is null ? null : CheckHash(controlHash);
        await gate.WaitAsync(cancellation);
        try
        {
            var room = GetRoom(member);
            var source = room.Data.Source;
            if (source is null || source.Size != size || source.FirstSha256 != firstHash)
                throw new RoomException("Failed · Размер или SHA-256 первого блока не совпадает.");

            if (!source.Complete)
            {
                if (member.Participant.Slot != "A" || controlHash is null)
                    throw new RoomException("Дождитесь проверки источника участником A.");

                var data = room.Data with { Source = source with { ControlSha256 = controlHash } };
                await store.Save(data, cancellation);
                room.Data = data;
            }
            else if (source.ControlSha256 != controlHash)
            {
                throw new RoomException("Failed · SHA-256 контрольного блока не совпадает.");
            }

            int index = room.Members.FindIndex(entry => entry.Participant.Id == member.Participant.Id);
            var entry = room.Members[index];
            room.Members[index] = entry with { Participant = entry.Participant with { SourceVerified = true } };
            room.Revision++;
            return Snapshot(room);
        }
        finally { gate.Release(); }
    }

    public async Task<string> SignalTarget(Membership member, Guid target, CancellationToken cancellation)
    {
        await gate.WaitAsync(cancellation);
        try
        {
            return GetRoom(member).Members.FirstOrDefault(entry =>
                entry.Participant.Id == target && entry.Participant.Id != member.Participant.Id)?.ConnectionId
                ?? throw new RoomException("Участник отключился.");
        }
        finally { gate.Release(); }
    }

    public Task<RoomUpdate> BeginWork(Membership member, long[] saved, double speed, CancellationToken cancellation) =>
        ChangeWork(member, (room, id, source) =>
        {
            room.Work.Begin(id, source, saved, speed);
            diagnostics.Participant("DownloadStarted", member);
        }, cancellation);

    public Task<RoomUpdate> SetSourceAvailability(Membership member, bool available, double speed, CancellationToken cancellation) =>
        ChangeWork(member, (room, id, source) =>
        {
            room.Work.SetSourceAvailability(id, source, available, speed);
            diagnostics.Participant(available ? "SourceAvailable" : "SourceUnavailable", member);
        }, cancellation);

    public Task<RoomUpdate> RejectBlock(Membership member, long index, Guid? unstartedLease, CancellationToken cancellation) =>
        ChangeWork(member, (room, id, source) => room.Work.RejectBlock(id, source, index, unstartedLease), cancellation);

    public Task<RoomUpdate> CommitHttp(Membership member, Guid lease, long index, double speed, CancellationToken cancellation) =>
        ChangeWork(member, (room, id, source) => room.Work.CommitHttp(id, source, lease, index, speed), cancellation);

    public async Task CommitPeer(Membership member, long index, CancellationToken cancellation)
    {
        await gate.WaitAsync(cancellation);
        try
        {
            var room = GetRoom(member);
            room.Work.CommitPeer(member.Participant.Id, room.Data.Source!, index);
        }
        finally { gate.Release(); }
    }

    public Task<RoomUpdate> EndWork(Membership member, Guid lease, CancellationToken cancellation) =>
        ChangeWork(member, (room, id, source) => room.Work.End(id, source, lease), cancellation);

    public Task<RoomUpdate> CancelWork(Membership member, CancellationToken cancellation) =>
        ChangeWork(member, (room, id, source) => room.Work.Leave(id, source), cancellation);

    public Task<RoomUpdate> ReportProgress(Membership member, CopyProgress progress, CancellationToken cancellation) =>
        ChangeWork(member, (room, id, source) =>
        {
            progress.Validate(id, source.Size);
            int index = room.Members.FindIndex(entry => entry.ConnectionId == member.ConnectionId);
            var entry = room.Members[index];
            room.Members[index] = entry with { Participant = entry.Participant with { Progress = progress } };
        }, cancellation);

    public Task<RoomUpdate> ReportDigest(Membership member, string sha256, CancellationToken cancellation)
    {
        sha256 = CheckHash(sha256);
        return ChangeWork(member, (room, id, _) =>
        {
            if (room.Data.Reference is { } reference && reference != sha256)
                throw new RoomException("Failed · SHA-256 файла не совпадает с эталоном.");
            int index = room.Members.FindIndex(entry => entry.Participant.Id == id);
            var entry = room.Members[index];
            room.Members[index] = entry with { Participant = entry.Participant with { Digest = sha256 } };
            var mismatches = room.Members.Where(other =>
                other.Participant.Digest is { } digest && digest != sha256).ToArray();
            if (mismatches.Length == 0)
                diagnostics.Participant("DownloadCompleted", member);
            else
            {
                diagnostics.ClientFailure(member, "completed", "PEER_DIGEST_MISMATCH");
                foreach (var other in mismatches)
                    diagnostics.ClientFailure(other, "completed", "PEER_DIGEST_MISMATCH");
            }
        }, cancellation);
    }

    private async Task<RoomUpdate> ChangeWork(Membership member, Action<ActiveRoom, Guid, SourceLayout> change,
        CancellationToken cancellation)
    {
        await gate.WaitAsync(cancellation);
        try
        {
            var room = GetRoom(member);
            var participant = room.Members.Single(entry => entry.Participant.Id == member.Participant.Id).Participant;
            if (!participant.SourceVerified || room.Data.Source is not { Complete: true } source)
                throw new RoomException("Сначала проверьте источник.");
            change(room, participant.Id, source);
            room.Revision++;
            return Snapshot(room);
        }
        finally { gate.Release(); }
    }

    public async Task<RoomUpdate?> Leave(Membership member)
    {
        await gate.WaitAsync();
        try
        {
            if (!active.TryGetValue(member.RoomId, out var room))
                return null;

            if (room.Members.RemoveAll(entry => entry.ConnectionId == member.ConnectionId) == 0)
                return null;
            var remaining = room.Work.Remaining(member.Participant.Id);
            diagnostics.Disconnected(member, remaining, room.Members.Count);
            if (remaining is not null && room.Members.Count > 0) room.RecoveryJournal.Disconnected(remaining);
            room.Work.Leave(member.Participant.Id, room.Data.Source);
            if (room.Members.Count > 0)
            {
                room.Revision++;
                return Snapshot(room);
            }

            // The final disconnect starts a new countdown even if the request has been cancelled.
            active.Remove(member.RoomId);
            await store.Save(room.Data with { ExpiresAt = clock.GetUtcNow().AddHours(24).UtcDateTime },
                CancellationToken.None);
            return null;
        }
        finally { gate.Release(); }
    }

    private ActiveRoom GetRoom(Membership member) =>
        active.TryGetValue(member.RoomId, out var room) &&
        room.Members.Any(entry => entry.ConnectionId == member.ConnectionId)
            ? room : throw new RoomException("Войдите в комнату.");

    private static Admission AddMember(ActiveRoom room, string connectionId, string name)
    {
        var entry = new Membership(room.Data.Id, new Participant(Guid.NewGuid(), name, FreeSlot(room), false), connectionId);
        room.Members.Add(entry);
        room.Revision++;
        return new Admission(entry, Snapshot(room));
    }

    private static string FreeSlot(ActiveRoom room) => new[] { "A", "B", "C" }.First(candidate =>
        room.Members.All(entry => entry.Participant.Slot != candidate));

    private static RoomUpdate Snapshot(ActiveRoom room) => new(
        new RoomSnapshot(room.Data.Id, room.Data.Reference, room.Data.Source,
            room.Members.Select(entry => entry.Participant with
                { HttpBytesPerSecond = room.Work.ActiveHttpSpeed(entry.Participant.Id) }).ToArray(),
            room.Revision, SourceLayout.BlockSize,
            room.Work.Assignments, room.Returning.Count > 0),
        room.Members.Select(entry => entry.ConnectionId).ToArray());

    private static string CheckName(string? name)
    {
        name = name?.Trim();
        return name is { Length: > 0 and <= 48 } && !name.Any(char.IsControl)
            ? name : throw new RoomException("Введите имя длиной от 1 до 48 символов.");
    }

    private static string CheckHash(string? hash) =>
        hash is { Length: 64 } && hash.All(Uri.IsHexDigit)
            ? hash.ToLowerInvariant() : throw new RoomException("Введите SHA-256 из 64 шестнадцатеричных символов.");
}
