namespace SwarmDownload.Domain.Rooms.Work;

/// <summary>
/// Tracks a participant's held and rejected blocks, HTTP speed, and source availability for range
/// planning.
/// </summary>
internal sealed class ParticipantWork
{
    public HashSet<long> Held { get; } = [];
    public HashSet<long> Rejected { get; } = [];
    public double? Speed { get; set; }
    public bool SourceAvailable { get; set; } = true;
}
