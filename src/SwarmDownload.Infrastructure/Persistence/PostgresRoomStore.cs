using Microsoft.EntityFrameworkCore;
using SwarmDownload.Application.Rooms.Persistence;
using SwarmDownload.Domain.Rooms;

namespace SwarmDownload.Infrastructure.Persistence;

/// <summary>
/// Persists and retrieves room metadata in PostgreSQL through EF Core using a separate context for
/// each operation.
/// </summary>
internal sealed class PostgresRoomStore(IDbContextFactory<RoomDbContext> factory, RoomDatabaseInitializer database)
    : IRoomStore
{
    public async Task<StoredRoom?> Find(Guid id, CancellationToken cancellation)
    {
        await database.EnsureInitialized(cancellation);
        await using var db = await factory.CreateDbContextAsync(cancellation);
        var row = await db.Rooms.AsNoTracking().SingleOrDefaultAsync(room => room.Id == id, cancellation);
        if (row is null)
            return null;

        var source = row.FileSize is { } size
            ? new SourceLayout(size, row.FirstHash ?? throw new InvalidOperationException("Missing first-block hash."),
                row.ControlBlock, row.ControlHash)
            : null;
        return new StoredRoom(row.Id, row.ReferenceHash, source, row.ExpiresAt);
    }

    public async Task Add(StoredRoom room, CancellationToken cancellation)
    {
        await database.EnsureInitialized(cancellation);
        await using var db = await factory.CreateDbContextAsync(cancellation);
        db.Rooms.Add(new RoomRow
        {
            Id = room.Id,
            ReferenceHash = room.Reference,
            FileSize = room.Source?.Size,
            FirstHash = room.Source?.FirstSha256,
            ControlBlock = room.Source?.ControlBlock,
            ControlHash = room.Source?.ControlSha256,
            ExpiresAt = room.ExpiresAt
        });
        await db.SaveChangesAsync(cancellation);
    }

    public async Task Save(StoredRoom room, CancellationToken cancellation)
    {
        await database.EnsureInitialized(cancellation);
        await using var db = await factory.CreateDbContextAsync(cancellation);
        var source = room.Source;
        // Commit source metadata and the countdown in one update without loading a tracked entity.
        await db.Rooms.Where(row => row.Id == room.Id).ExecuteUpdateAsync(setters => setters
            .SetProperty(row => row.ReferenceHash, room.Reference)
            .SetProperty(row => row.FileSize, source == null ? null : source.Size)
            .SetProperty(row => row.FirstHash, source == null ? null : source.FirstSha256)
            .SetProperty(row => row.ControlBlock, source == null ? null : source.ControlBlock)
            .SetProperty(row => row.ControlHash, source == null ? null : source.ControlSha256)
            .SetProperty(row => row.ExpiresAt, room.ExpiresAt), cancellation);
    }
}
