namespace SwarmDownload.Domain.Rooms.Work;

/// <summary>
/// Identifies a participant's HTTP assignment with an inclusive start and exclusive end. The stop
/// flag requests a handoff or early finish.
/// </summary>
public sealed record RangeLease(Guid Id, Guid ParticipantId, long FirstBlock, long EndBlock, bool StopRequested);
