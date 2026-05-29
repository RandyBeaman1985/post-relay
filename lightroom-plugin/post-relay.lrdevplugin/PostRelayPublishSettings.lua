local settings = {}

function settings.sectionsForTopOfDialog()
  return {
    {
      title = "Post Relay",
      synopsis = "Configure the local daemon URL and API key.",
      bind_to_object = "publishService",
      fields = {
        {
          title = "Server URL",
          value = "serverUrl",
        },
        {
          title = "API Key",
          value = "apiKey",
        },
      },
    },
  }
end

return settings
