namespace SwarmDownload.Infrastructure.Persistence;

/// <summary>
/// Represents the persisted fields of one row in the rooms table for EF Core queries and writes.
/// </summary>
internal sealed class RoomRow
{
    public Guid Id { get; set; }
    public string? ReferenceHash { get; set; }
    public long? FileSize { get; set; }
    public string? FirstHash { get; set; }
    public long? ControlBlock { get; set; }
    public string? ControlHash { get; set; }
    public DateTime? ExpiresAt { get; set; }
}
