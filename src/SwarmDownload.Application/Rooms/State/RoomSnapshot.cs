using SwarmDownload.Application.Rooms.Admissions;
using SwarmDownload.Domain.Rooms;
using SwarmDownload.Domain.Rooms.Work;

namespace SwarmDownload.Application.Rooms.State;

/// <summary>
/// Provides the versioned view of the source, participants, assignments, and recovery status sent to
/// room clients.
/// </summary>
public sealed record RoomSnapshot(
    Guid Id, string? Reference, SourceLayout? Source, Participant[] Participants, long Revision, int BlockSize,
    RangeLease[] Assignments, bool Recovering);
