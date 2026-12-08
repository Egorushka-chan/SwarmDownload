namespace SwarmDownload.Domain.Rooms.Work;

/// <summary>
/// Identifies a known HTTP lease and its uncommitted block range so the room can restore it after
/// reconnection.
/// </summary>
public sealed record RunningRange(Guid Id, long NextBlock, long EndBlock);
