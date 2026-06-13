local http = {}

local LrHttp = import "LrHttp"

local function escapeString(value)
  return value
    :gsub("\\", "\\\\")
    :gsub("\"", "\\\"")
    :gsub("\b", "\\b")
    :gsub("\f", "\\f")
    :gsub("\n", "\\n")
    :gsub("\r", "\\r")
    :gsub("\t", "\\t")
end

local function isArray(value)
  if type(value) ~= "table" then
    return false
  end
  local maxIndex = 0
  local count = 0
  for key, _ in pairs(value) do
    if type(key) ~= "number" or key < 1 or math.floor(key) ~= key then
      return false
    end
    if key > maxIndex then
      maxIndex = key
    end
    count = count + 1
  end
  return maxIndex == count
end

local function encodeJson(value)
  local valueType = type(value)
  if valueType == "nil" then
    return "null"
  end
  if valueType == "boolean" then
    return value and "true" or "false"
  end
  if valueType == "number" then
    return tostring(value)
  end
  if valueType == "string" then
    return "\"" .. escapeString(value) .. "\""
  end
  if valueType ~= "table" then
    error("Unsupported JSON value type: " .. valueType)
  end
  if isArray(value) then
    local items = {}
    for index = 1, #value do
      items[#items + 1] = encodeJson(value[index])
    end
    return "[" .. table.concat(items, ",") .. "]"
  end
  local items = {}
  for key, itemValue in pairs(value) do
    items[#items + 1] = encodeJson(tostring(key)) .. ":" .. encodeJson(itemValue)
  end
  return "{" .. table.concat(items, ",") .. "}"
end

function http.postJson(url, body, headers)
  headers = headers or {}
  headers["Content-Type"] = "application/json"
  local responseBody, responseHeaders = LrHttp.post(url, encodeJson(body), headers)
  return {
    success = responseBody ~= nil,
    body = responseBody,
    headers = responseHeaders,
    requestHeaders = headers,
    url = url,
  }
end

return http
