using SwarmDownload.Application.Rooms.State;

namespace SwarmDownload.Application.Rooms.Admissions;

/// <summary>
/// Returns a membership and room update after create, join, or resume, along with a recovery deadline
/// when one is scheduled.
/// </summary>
public sealed record Admission(Membership Member, RoomUpdate Update, DateTimeOffset? RecoveryDeadline = null);
