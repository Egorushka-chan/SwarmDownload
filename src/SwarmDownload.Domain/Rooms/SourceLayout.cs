namespace SwarmDownload.Domain.Rooms;

/// <summary>
/// Describes the file size and block hashes that participants compare to verify that their sources
/// match.
/// </summary>
public sealed record SourceLayout(long Size, string FirstSha256, long? ControlBlock, string? ControlSha256)
{
    public const int BlockSize = 4 * 1024 * 1024;
    public bool Complete => ControlBlock is null || ControlSha256 is not null;
}
