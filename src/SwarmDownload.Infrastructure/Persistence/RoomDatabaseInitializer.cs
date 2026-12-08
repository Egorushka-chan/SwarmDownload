using Microsoft.EntityFrameworkCore;

namespace SwarmDownload.Infrastructure.Persistence;

/// <summary>
/// Applies migrations on first use and sets expiry times for rooms marked active when the previous
/// process stopped.
/// </summary>
internal sealed class RoomDatabaseInitializer(IDbContextFactory<RoomDbContext> factory, TimeProvider clock)
{
    private readonly SemaphoreSlim gate = new(1);
    private bool initialized;

    public async Task EnsureInitialized(CancellationToken cancellation)
    {
        await gate.WaitAsync(cancellation);
        try
        {
            if (initialized)
                return;

            await using var db = await factory.CreateDbContextAsync(cancellation);
            await db.Database.MigrateAsync(cancellation);

            // A missing expiry marks a room that was active when the previous process stopped.
            var expiresAt = clock.GetUtcNow().AddHours(24).UtcDateTime;
            await db.Rooms.Where(room => room.ExpiresAt == null)
                .ExecuteUpdateAsync(setters => setters.SetProperty(room => room.ExpiresAt, expiresAt), cancellation);
            initialized = true;
        }
        finally { gate.Release(); }
    }
}
