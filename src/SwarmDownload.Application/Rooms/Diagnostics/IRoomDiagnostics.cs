using SwarmDownload.Application.Rooms.Admissions;
using SwarmDownload.Domain.Rooms.Work;

namespace SwarmDownload.Application.Rooms.Diagnostics;

/// <summary>
/// Defines how the application reports participant events, range recovery, and client failures for
/// diagnostics.
/// </summary>
public interface IRoomDiagnostics
{
    /// <summary>Records a named event for a participant in a room.</summary>
    void Participant(string eventName, Membership member);

    /// <summary>Records a departure, any unfinished HTTP work, and how many participants remain.</summary>
    void Disconnected(Membership member, RangeLease? remaining, int connected);

    /// <summary>Links a replacement lease to the unfinished blocks it took over from the previous lease.</summary>
    /// <param name="roomId">The room where the work was reassigned.</param>
    /// <param name="next">The lease taking over the work.</param>
    /// <param name="previous">The lease that originally held the work.</param>
    /// <param name="first">The first reassigned block, inclusive.</param>
    /// <param name="end">The end of the reassigned interval, exclusive.</param>
    void Reassigned(Guid roomId, RangeLease next, RangeLease previous, long first, long end);

    /// <summary>Records the first successful block commit on a replacement lease.</summary>
    void Continued(Guid roomId, RangeLease lease);

    /// <summary>Records the stage and diagnostic code for a participant's download failure.</summary>
    void ClientFailure(Membership member, string stage, string code);
}
