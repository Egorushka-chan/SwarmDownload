using Microsoft.AspNetCore.Diagnostics.HealthChecks;
using Npgsql;
using SwarmDownload.Server.Infrastructure;
using SwarmDownload.Server.Rooms;
using SwarmDownload.Server.Scheduling;

var builder = WebApplication.CreateBuilder(args);
builder.Logging.ClearProviders();
builder.Logging.AddJsonConsole(options =>
{
    options.UseUtcTimestamp = true;
    options.TimestampFormat = "yyyy-MM-dd'T'HH:mm:ss.fff'Z'";
});
// Framework and driver messages can contain raw request targets or configuration values.
builder.Logging.AddFilter((category, _) => category?.StartsWith("SwarmDownload.Server.", StringComparison.Ordinal) == true);
builder.Services.AddHealthChecks().AddCheck<PostgresReadinessCheck>("postgres");
builder.Services.AddSignalR();
builder.Services.AddSingleton(TimeProvider.System);
builder.Services.AddSingleton(_ => NpgsqlDataSource.Create(
    builder.Configuration.GetConnectionString("Postgres") ?? ""));
builder.Services.AddSingleton<IRoomStore, PostgresRoomStore>();
builder.Services.AddSingleton<RoomCoordinator>();
builder.Services.AddSingleton<RoomDiagnostics>();
builder.Services.AddSingleton<RoomRecoveryScheduler>();
builder.Services.AddSingleton<IRangePlanningStrategy>(
    new AdaptiveRangePlanning(builder.Configuration.GetValue("RangePlanning:EnableHandoffs", true)));
builder.Services.AddSingleton<RoomAccess>();

var app = builder.Build();
var log = app.Services.GetRequiredService<ILoggerFactory>().CreateLogger("SwarmDownload.Server.Host");
app.UseExceptionHandler(errorApp => errorApp.Run(context =>
{
    log.LogError("{Event}", "UnhandledRequestFailure");
    context.Response.StatusCode = StatusCodes.Status500InternalServerError;
    return Task.CompletedTask;
}));
app.UseDefaultFiles();
app.UseStaticFiles();
app.MapHealthChecks("/health/live", new HealthCheckOptions { Predicate = _ => false });
app.MapHealthChecks("/health/ready");
app.MapHub<RoomHub>("/room");
try
{
    await app.StartAsync();
    log.LogInformation("{Event}", "ServerStarted");
    await app.WaitForShutdownAsync();
}
catch (Exception)
{
    log.LogCritical("{Event}", "ServerFailed");
    Environment.ExitCode = 1;
}
finally { await app.DisposeAsync(); }
