using SwarmDownload.Application.Rooms.Admissions;
using SwarmDownload.Application.Rooms.Diagnostics;
using SwarmDownload.Application.Rooms.Persistence;
using SwarmDownload.Domain.Rooms.Work;

namespace SwarmDownload.Application.Rooms.State;

/// <summary>
/// Holds the in-memory state of an active room, including membership, download work, and the current
/// recovery window.
/// </summary>
internal sealed class ActiveRoom(StoredRoom data, RoomWork work, RangeRecoveryJournal recoveryJournal)
{
    public StoredRoom Data { get; set; } = data;
    public List<Membership> Members { get; } = [];
    public RoomWork Work { get; } = work;
    public RangeRecoveryJournal RecoveryJournal { get; } = recoveryJournal;
    public long Revision { get; set; }
    public HashSet<Guid> Returning { get; } = [];
    public DateTimeOffset? RecoveryDeadline { get; set; }
}
