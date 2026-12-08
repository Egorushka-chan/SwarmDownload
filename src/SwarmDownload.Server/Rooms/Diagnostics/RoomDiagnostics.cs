using System.Security.Cryptography;
using SwarmDownload.Application.Rooms.Admissions;
using SwarmDownload.Application.Rooms.Diagnostics;
using SwarmDownload.Domain.Rooms.Work;

namespace SwarmDownload.Server.Rooms.Diagnostics;

/// <summary>
/// Writes structured room and download events using correlation IDs that can be shared with support.
/// </summary>
internal sealed class RoomDiagnostics(ILogger<RoomDiagnostics> log) : IRoomDiagnostics
{
    public static string RoomId(Guid id) => PublicId("room", id);

    public static DiagnosticIds Identify(Membership member) =>
        new(RoomId(member.RoomId), PublicId("participant", member.Participant.Id));

    public void Participant(string eventName, Membership member)
    {
        var ids = Identify(member);
        log.LogInformation("{Event} for room {DiagnosticRoomId}, participant {DiagnosticParticipantId}",
            eventName, ids.RoomId, ids.ParticipantId);
    }

    public void Disconnected(Membership member, RangeLease? remaining, int connected)
    {
        var ids = Identify(member);
        log.LogInformation(
            "{Event} in room {DiagnosticRoomId}, participant {DiagnosticParticipantId}, {Connected} remaining, " +
            "lease {PreviousLeaseId}, remaining blocks [{FirstBlock}, {EndBlockExclusive})",
            "ParticipantDisconnected", ids.RoomId, ids.ParticipantId, connected, remaining?.Id,
            remaining?.FirstBlock, remaining?.EndBlock);
    }

    public void Reassigned(Guid roomId, RangeLease next, RangeLease previous, long first, long end) =>
        log.LogInformation(
            "{Event} in room {DiagnosticRoomId}: blocks [{FirstBlock}, {EndBlockExclusive}) from lease " +
            "{PreviousLeaseId} to {LeaseId}, participant {DiagnosticParticipantId}",
            "RangeReassigned", RoomId(roomId), first, end, previous.Id, next.Id, PublicId("participant", next.ParticipantId));

    public void Continued(Guid roomId, RangeLease lease) =>
        log.LogInformation("{Event} in room {DiagnosticRoomId}, lease {LeaseId}, participant {DiagnosticParticipantId}",
            "RangeContinued", RoomId(roomId), lease.Id, PublicId("participant", lease.ParticipantId));

    public void ClientFailure(Membership member, string stage, string code)
    {
        var ids = Identify(member);
        log.LogWarning("{Event} in room {DiagnosticRoomId}, participant {DiagnosticParticipantId}, stage {Stage}, code {Code}",
            "DownloadFailed", ids.RoomId, ids.ParticipantId, stage, code);
    }

    private static string PublicId(string scope, Guid id)
    {
        // Keep correlation IDs stable without exposing usable room invitations in logs.
        var digest = SHA256.HashData(id.ToByteArray());
        return $"{scope}-{Convert.ToHexStringLower(digest.AsSpan(0, 16))}";
    }
}
