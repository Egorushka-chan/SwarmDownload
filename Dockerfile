FROM node:24-alpine AS client
WORKDIR /client
COPY src/client/package*.json ./
RUN npm ci
COPY src/client/ ./
RUN npm run build

FROM mcr.microsoft.com/dotnet/sdk:10.0 AS server
WORKDIR /repo
COPY Directory.Build.props .
COPY src/SwarmDownload.Domain/ src/SwarmDownload.Domain/
COPY src/SwarmDownload.Application/ src/SwarmDownload.Application/
COPY src/SwarmDownload.Infrastructure/ src/SwarmDownload.Infrastructure/
COPY src/SwarmDownload.Server/ src/SwarmDownload.Server/
COPY --from=client /client/dist/ src/SwarmDownload.Server/wwwroot/
RUN dotnet restore src/SwarmDownload.Server --locked-mode \
    && dotnet publish src/SwarmDownload.Server --no-restore -c Release -o /out

FROM mcr.microsoft.com/dotnet/aspnet:10.0
WORKDIR /app
COPY --from=server /out/ .
USER $APP_UID
ENTRYPOINT ["dotnet", "SwarmDownload.Server.dll"]
