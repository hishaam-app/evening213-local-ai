"""
Release metadata. The release workflow (.github/workflows/release.yml) rewrites VERSION on every
push to main, so each published build knows exactly which release it is.
"""
VERSION = "0.9.0"

# GitHub repository the app updates itself from, as "owner/name". Empty = updates off.
# Can also be set with the environment variable E213_UPDATE_REPO.
GITHUB_REPO = ""

# Name of the zipped Windows build attached to every release.
ASSET_NAME = "evening213-local-windows.zip"

# evening213 cloud: OpenAI-compatible endpoint of the paid evening213 service (models + orchestration).
# Empty until the service launches; set it here and push, and every installed app picks it up with
# the next auto-update. Can also be set with E213_CLOUD_URL.
CLOUD_URL = ""
CLOUD_NAME = "evening213 cloud"
CLOUD_SIGNUP_URL = ""
