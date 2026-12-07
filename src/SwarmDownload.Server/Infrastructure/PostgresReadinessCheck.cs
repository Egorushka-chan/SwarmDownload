using Microsoft.Extensions.Diagnostics.HealthChecks;
using Npgsql;

namespace SwarmDownload.Server.Infrastructure;

internal sealed class PostgresReadinessCheck(IConfiguration configuration, ILogger<PostgresReadinessCheck> log) : IHealthCheck
{
    public async Task<HealthCheckResult> CheckHealthAsync(
        HealthCheckContext context, CancellationToken cancellationToken = default)
    {
        var connectionString = configuration.GetConnectionString("Postgres");
        if (string.IsNullOrWhiteSpace(connectionString))
            return HealthCheckResult.Unhealthy("PostgreSQL connection is not configured.");

        try
        {
            await using var connection = new NpgsqlConnection(connectionString);
            await connection.OpenAsync(cancellationToken);
            await using var command = new NpgsqlCommand("SELECT 1", connection);
            await command.ExecuteScalarAsync(cancellationToken);
            return HealthCheckResult.Healthy();
        }
        catch (Exception) when (!cancellationToken.IsCancellationRequested)
        {
            log.LogWarning("{Event}", "PostgresReadinessFailed");
            return HealthCheckResult.Unhealthy("PostgreSQL probe failed.");
        }
    }
}
