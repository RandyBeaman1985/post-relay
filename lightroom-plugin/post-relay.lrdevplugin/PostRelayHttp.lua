local http = {}

local LrHttp = import "LrHttp"
local LrJson = import "LrJson"

function http.postJson(url, body, headers)
  headers = headers or {}
  headers["Content-Type"] = "application/json"
  local responseBody, responseHeaders = LrHttp.post(url, LrJson.encode(body), headers)
  return {
    success = responseBody ~= nil,
    body = responseBody,
    headers = responseHeaders,
    requestHeaders = headers,
    url = url,
  }
end

return http
