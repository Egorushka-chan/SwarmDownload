using SwarmDownload.Application.Ice;
using SwarmDownload.Application.Rooms.State;
using SwarmDownload.Server.Rooms.Diagnostics;

namespace SwarmDownload.Server.Rooms.SignalR;

/// <summary>
/// Returns room state, ICE settings, a recovery proof, and diagnostic IDs to the browser on create,
/// join, or resume.
/// </summary>
internal sealed record JoinedRoom(Guid ParticipantId, RoomSnapshot Room, IceAccess Ice, string ResumeProof,
    DiagnosticIds Diagnostics);
