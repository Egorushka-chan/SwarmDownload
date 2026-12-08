using Microsoft.EntityFrameworkCore;
using Microsoft.EntityFrameworkCore.Design;

namespace SwarmDownload.Infrastructure.Persistence;

/// <summary>
/// Creates a PostgreSQL context for EF Core tooling to inspect the model and generate migrations
/// outside the running server.
/// </summary>
internal sealed class RoomDbContextFactory : IDesignTimeDbContextFactory<RoomDbContext>
{
    public RoomDbContext CreateDbContext(string[] args)
    {
        var options = new DbContextOptionsBuilder<RoomDbContext>().UseNpgsql().Options;
        return new RoomDbContext(options);
    }
}
