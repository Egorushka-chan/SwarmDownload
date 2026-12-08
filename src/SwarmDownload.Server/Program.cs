using Microsoft.AspNetCore.Diagnostics.HealthChecks;
using SwarmDownload.Application.Ice;
using SwarmDownload.Application.Rooms;
using SwarmDownload.Application.Rooms.Diagnostics;
using SwarmDownload.Domain.Scheduling;
using SwarmDownload.Infrastructure.Persistence;
using SwarmDownload.Infrastructure.Turn;
using SwarmDownload.Server.Rooms.Access;
using SwarmDownload.Server.Rooms.Diagnostics;
using SwarmDownload.Server.Rooms.SignalR;

var builder = WebApplication.CreateBuilder(args);
builder.Logging.ClearProviders();
builder.Logging.AddJsonConsole(options =>
{
    options.UseUtcTimestamp = true;
    options.TimestampFormat = "yyyy-MM-dd'T'HH:mm:ss.fff'Z'";
});
// Framework and driver messages can contain raw request targets or configuration values.
builder.Logging.AddFilter((category, _) => category?.StartsWith("SwarmDownload.", StringComparison.Ordinal) == true);
builder.Services.AddPostgresRoomPersistence(builder.Configuration.GetConnectionString("Postgres"));
builder.Services.AddSignalR();
builder.Services.AddSingleton(TimeProvider.System);
builder.Services.AddSingleton<RoomCoordinator>();
builder.Services.AddSingleton<IRoomDiagnostics, RoomDiagnostics>();
builder.Services.AddSingleton<RoomRecoveryScheduler>();
builder.Services.AddSingleton<IRangePlanningStrategy>(
    new AdaptiveRangePlanning(builder.Configuration.GetValue("RangePlanning:EnableHandoffs", true)));
builder.Services.AddSingleton<RoomAccess>();
builder.Services.AddSingleton<IIceAccessProvider, CoturnCredentialProvider>();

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
