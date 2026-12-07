using Npgsql;
using NpgsqlTypes;
using SwarmDownload.Server.Rooms;

namespace SwarmDownload.Server.Infrastructure;

internal sealed class PostgresRoomStore(NpgsqlDataSource dataSource, TimeProvider clock) : IRoomStore
{
    // RoomCoordinator serializes callers. A failed initialization can be retried.
    private bool initialized;

    private async Task EnsureSchema(CancellationToken cancellation)
    {
        if (initialized)
            return;

        await using var create = dataSource.CreateCommand("""
            CREATE TABLE IF NOT EXISTS rooms (
                id uuid PRIMARY KEY,
                reference_hash text,
                file_size bigint,
                first_hash text,
                control_block bigint,
                control_hash text,
                expires_at timestamptz
            )
            """);
        await create.ExecuteNonQueryAsync(cancellation);
        await using var recover = dataSource.CreateCommand("UPDATE rooms SET expires_at = $1 WHERE expires_at IS NULL");
        recover.Parameters.AddWithValue(clock.GetUtcNow().AddHours(24).UtcDateTime);
        await recover.ExecuteNonQueryAsync(cancellation);
        initialized = true;
    }

    public async Task<StoredRoom?> Find(Guid id, CancellationToken cancellation)
    {
        await EnsureSchema(cancellation);
        await using var command = dataSource.CreateCommand("""
            SELECT reference_hash, file_size, first_hash, control_block, control_hash, expires_at
            FROM rooms WHERE id = $1
            """);
        command.Parameters.AddWithValue(id);
        await using var reader = await command.ExecuteReaderAsync(cancellation);
        if (!await reader.ReadAsync(cancellation))
            return null;

        var source = reader.IsDBNull(1) ? null : new SourceLayout(
            reader.GetInt64(1), reader.GetString(2),
            reader.IsDBNull(3) ? null : reader.GetInt64(3), ReadText(4));
        return new StoredRoom(id, ReadText(0), source, reader.IsDBNull(5) ? null : reader.GetDateTime(5));

        string? ReadText(int ordinal) => reader.IsDBNull(ordinal) ? null : reader.GetString(ordinal);
    }

    public Task Add(StoredRoom room, CancellationToken cancellation) => Write("""
        INSERT INTO rooms (id, reference_hash, file_size, first_hash, control_block, control_hash, expires_at)
        VALUES ($1, $2, $3, $4, $5, $6, $7)
        """, room, cancellation);

    public Task Save(StoredRoom room, CancellationToken cancellation) => Write("""
        UPDATE rooms SET reference_hash = $2, file_size = $3, first_hash = $4,
            control_block = $5, control_hash = $6, expires_at = $7 WHERE id = $1
        """, room, cancellation);

    private async Task Write(string sql, StoredRoom room, CancellationToken cancellation)
    {
        await EnsureSchema(cancellation);
        await using var command = dataSource.CreateCommand(sql);
        command.Parameters.AddWithValue(room.Id);
        command.Parameters.AddWithValue(NpgsqlDbType.Text, (object?)room.Reference ?? DBNull.Value);
        command.Parameters.AddWithValue(NpgsqlDbType.Bigint, (object?)room.Source?.Size ?? DBNull.Value);
        command.Parameters.AddWithValue(NpgsqlDbType.Text, (object?)room.Source?.FirstSha256 ?? DBNull.Value);
        command.Parameters.AddWithValue(NpgsqlDbType.Bigint, (object?)room.Source?.ControlBlock ?? DBNull.Value);
        command.Parameters.AddWithValue(NpgsqlDbType.Text, (object?)room.Source?.ControlSha256 ?? DBNull.Value);
        command.Parameters.AddWithValue(NpgsqlDbType.TimestampTz, (object?)room.ExpiresAt ?? DBNull.Value);
        await command.ExecuteNonQueryAsync(cancellation);
    }
}
