namespace SwarmDownload.Domain.Scheduling;

/// <summary>
/// Describes an assignment's remaining bytes and measured HTTP speed so the planner can estimate when
/// it will finish.
/// </summary>
public sealed record ActiveRange(Guid ParticipantId, long RemainingBytes, double BytesPerSecond);
