local http = require "PostRelayHttp"

local publishServiceProvider = {}
local HANDSHAKE_PROTOCOL_VERSION = 1
local PLUGIN_VERSION = "0.1.0"

publishServiceProvider.small_icon = nil
publishServiceProvider.large_icon = nil

function publishServiceProvider.startDialog(propertyTable)
  propertyTable.serverUrl = propertyTable.serverUrl or "http://localhost:8765"
  propertyTable.apiKey = propertyTable.apiKey or ""
  propertyTable.handshakePath = "/lightroom/handshake"
  propertyTable.ingestPath = "/lightroom/ingest"
end

function publishServiceProvider.processRenderedPhotos(functionContext, exportContext)
  local publishSettings = exportContext.propertyTable or {}
  local handshakeUrl = (publishSettings.serverUrl or "http://localhost:8765") .. "/lightroom/handshake"
  http.postJson(handshakeUrl, {
    plugin_version = PLUGIN_VERSION,
    protocol_version = HANDSHAKE_PROTOCOL_VERSION,
  }, {
    ["X-Post-Relay-Api-Key"] = publishSettings.apiKey or "",
  })
  for _, rendition in exportContext:renditions() do
    local success, pathOrMessage = rendition:waitForRender()
    if not success then
      rendition:skipRender(pathOrMessage)
    end
  end
  local ingestUrl = (publishSettings.serverUrl or "http://localhost:8765") .. "/lightroom/ingest"
  http.postJson(ingestUrl, {
    session_id = "lr-session-placeholder",
    catalog_path = publishSettings.catalogPath or "",
    collection_name = publishSettings.collectionName or "Post Relay",
    photos = {},
  }, {
    ["X-Post-Relay-Api-Key"] = publishSettings.apiKey or "",
  })
end

return publishServiceProvider
