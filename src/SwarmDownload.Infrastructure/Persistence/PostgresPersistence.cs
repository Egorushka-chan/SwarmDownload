using Microsoft.EntityFrameworkCore;
using Microsoft.Extensions.DependencyInjection;
using SwarmDownload.Application.Rooms.Persistence;

namespace SwarmDownload.Infrastructure.Persistence;

/// <summary>
/// Registers the EF Core room store, database initialization, and PostgreSQL readiness probe with
/// dependency injection.
/// </summary>
public static class PostgresPersistence
{
    public static IServiceCollection AddPostgresRoomPersistence(this IServiceCollection services, string? connectionString)
    {
        // The coordinator is a singleton. Each persistence operation owns a separate context.
        services.AddDbContextFactory<RoomDbContext>(options => options.UseNpgsql(connectionString));
        services.AddSingleton<RoomDatabaseInitializer>();
        services.AddSingleton<IRoomStore, PostgresRoomStore>();
        services.AddHealthChecks().AddCheck<PostgresReadinessCheck>("postgres");
        return services;
    }
}
