using Microsoft.EntityFrameworkCore;
using Microsoft.Extensions.Diagnostics.HealthChecks;
using Microsoft.Extensions.Logging;

namespace SwarmDownload.Infrastructure.Persistence;

/// <summary>
/// Probes PostgreSQL connectivity so the readiness endpoint can report whether the database is
/// reachable.
/// </summary>
internal sealed class PostgresReadinessCheck(IDbContextFactory<RoomDbContext> factory, ILogger<PostgresReadinessCheck> log)
    : IHealthCheck
{
    public async Task<HealthCheckResult> CheckHealthAsync(
        HealthCheckContext context, CancellationToken cancellationToken = default)
    {
        await using var db = await factory.CreateDbContextAsync(cancellationToken);
        if (string.IsNullOrWhiteSpace(db.Database.GetConnectionString()))
            return HealthCheckResult.Unhealthy("PostgreSQL connection is not configured.");

        // Probe connectivity without migrating the database or resetting room deadlines.
        bool connected = await db.Database.CanConnectAsync(cancellationToken);
        cancellationToken.ThrowIfCancellationRequested();
        if (connected)
            return HealthCheckResult.Healthy();

        log.LogWarning("{Event}", "PostgresReadinessFailed");
        return HealthCheckResult.Unhealthy("PostgreSQL probe failed.");
    }
}
