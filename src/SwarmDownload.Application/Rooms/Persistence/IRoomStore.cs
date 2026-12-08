namespace SwarmDownload.Application.Rooms.Persistence;

/// <summary>
/// Defines the reads and writes for room metadata needed to reopen a room by invitation after a
/// restart.
/// </summary>
public interface IRoomStore
{
    /// <summary>Persists a newly created room so it can be found by invitation.</summary>
    Task Add(StoredRoom room, CancellationToken cancellation);

    /// <summary>Loads the room metadata associated with the invitation ID.</summary>
    /// <returns>The stored room, or <see langword="null"/> if the ID is unknown.</returns>
    Task<StoredRoom?> Find(Guid id, CancellationToken cancellation);

    /// <summary>Updates the persisted metadata and expiry of an existing room.</summary>
    Task Save(StoredRoom room, CancellationToken cancellation);
}
