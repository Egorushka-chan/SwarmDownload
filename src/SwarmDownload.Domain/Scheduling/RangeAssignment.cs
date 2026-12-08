namespace SwarmDownload.Domain.Scheduling;

/// <summary>
/// Pairs a participant with a proposed HTTP block range so the room can turn the proposal into a
/// lease.
/// </summary>
public sealed record RangeAssignment(Guid ParticipantId, BlockRange Blocks);
