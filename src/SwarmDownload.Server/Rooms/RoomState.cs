namespace SwarmDownload.Server.Rooms;

public sealed record SourceLayout(long Size, string FirstSha256, long? ControlBlock, string? ControlSha256)
{
    public const int BlockSize = 4 * 1024 * 1024;
    public bool Complete => ControlBlock is null || ControlSha256 is not null;
}

internal sealed record StoredRoom(Guid Id, string? Reference, SourceLayout? Source, DateTime? ExpiresAt);
public sealed record Participant(Guid Id, string Name, string Slot, bool SourceVerified, string? Digest = null,
    double? HttpBytesPerSecond = null);
public sealed record RangeLease(Guid Id, Guid ParticipantId, long FirstBlock, long EndBlock, bool StopRequested);
public sealed record RunningRange(Guid Id, long NextBlock, long EndBlock);
public sealed record WorkRecovery(long[] Saved, long[] Rejected, double Speed, bool SourceAvailable, RunningRange? Range, string? Digest);
public sealed record RoomSnapshot(
    Guid Id, string? Reference, SourceLayout? Source, Participant[] Participants, long Revision, int BlockSize,
    RangeLease[] Assignments, bool Recovering);
internal sealed record RoomUpdate(RoomSnapshot Room, string[] Connections);
internal sealed record Membership(Guid RoomId, Participant Participant, string ConnectionId);
internal sealed record Admission(Membership Member, RoomUpdate Update, DateTimeOffset? RecoveryDeadline = null);
internal sealed class RoomException(string message) : Exception(message);

internal interface IRoomStore
{
    Task Add(StoredRoom room, CancellationToken cancellation);
    Task<StoredRoom?> Find(Guid id, CancellationToken cancellation);
    Task Save(StoredRoom room, CancellationToken cancellation);
}
