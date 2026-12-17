# Music synthesis

Experimental host-only feature, off by default. The macOS app does not have a music UI and this does not port it
to Windows. The Python host and HTTP client do not need a Mac or local model weights.

Configure an [ACE Music V1 Flash HTTP service](https://github.com/ACE-Music/ACE-Music-V1-Flash/blob/main/docs/API.md)
running the Flash model. This is the service's base URL, not its web product or a `/v1/audio/speech` endpoint.
The service operator chooses the model; OpenVoice does not change it. The official server is loopback-only:
use an authenticated HTTPS gateway you control or forward it through an SSH tunnel, not a public unauthenticated port.
`OPENVOICE_MUSIC_KEY` is optional for a gateway that expects a bearer token; it is not an ACE server login.

From the repo on Windows, using PowerShell and Python 3.12:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r host/requirements.txt
$env:OPENVOICE_LABS = "1"
$env:OPENVOICE_MUSIC_URL = "https://music.example.com"
.\.venv\Scripts\python.exe -m host.sessions
```

In a second PowerShell window:

```powershell
$body = @{caption="Warm jazz piano and brushed drums"; duration=10} | ConvertTo-Json -Compress
Invoke-WebRequest -Uri http://127.0.0.1:8765/v1/sing -Method Post -ContentType application/json -Body ([Text.Encoding]::UTF8.GetBytes($body)) -OutFile song.wav
```

The host starts one job, polls the same session, then downloads its WAV, up to 32 MiB.
It never retries creation automatically. An upstream job may keep running if the call times out or the caller
disconnects. Only the explicitly supplied song fields go to the configured service.
