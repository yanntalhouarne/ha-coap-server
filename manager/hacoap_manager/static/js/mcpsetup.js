// The setup files for Claude Code, made in the page with an AI client key (Settings → AI assistant →
// Claude Desktop and Claude Code): opened once on the computer, each installs Claude Code if it isn't
// there (Anthropic's own installer), puts it on the PATH for good, adds the fleet's MCP server
// ("ha-coap") with the key, checks that the fleet answers, and deletes itself, as it holds the key.
// A page can't install anything itself: hence a file to open. Plain ASCII: cmd and Windows
// PowerShell 5.1 read it in the system's code page.

const NAME = 'ha-coap';
const INITIALIZE = '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25",'
  + '"capabilities":{},"clientInfo":{"name":"ha-coap setup","version":"1"}}}';

// Windows: a .cmd (opened with a double click), whose second half is PowerShell
const WINDOWS = String.raw`@echo off
rem Sets up Claude Code on this computer for the ha-coap plant fleet: installs Claude Code if it
rem isn't there, puts it on the PATH, adds the fleet's MCP server (ha-coap) with its key, and checks
rem that the fleet answers. Made by the ha-coap fleet manager (Settings, AI assistant). It deletes
rem itself when done, as it holds the key.
setlocal
set "HACOAP_SETUP=%~f0"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$t = [IO.File]::ReadAllText($env:HACOAP_SETUP); & ([ScriptBlock]::Create($t.Substring($t.IndexOf('#' + 'POWERSHELL'))))"
set "RC=%ERRORLEVEL%"
echo.
pause
if not "%RC%"=="0" exit /b %RC%
(goto) 2>nul & del "%~f0"
#POWERSHELL
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$url = '__URL__'
$key = '__KEY__'
Write-Host 'Setting up Claude Code for the ha-coap plant fleet' -ForegroundColor Cyan

# Where Claude Code is: on the PATH, or where its installer puts it (the home folder's .local\bin;
# HOME can differ from the user's profile folder, when another program set it)
function Find-Claude {
    $found = Get-Command claude -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($found) { return $found.Source }
    foreach ($folder in @($env:USERPROFILE, $env:HOME)) {
        if ($folder) {
            $exe = Join-Path $folder '.local\bin\claude.exe'
            if (Test-Path -LiteralPath $exe) { return $exe }
        }
    }
}

$claude = Find-Claude
if ($claude) {
    Write-Host "Claude Code is installed already: $claude"
} else {
    Write-Host 'Installing Claude Code (Anthropic''s installer, from claude.ai)...'
    $installer = Join-Path $env:TEMP 'claude-code-install.ps1'
    try {
        Invoke-WebRequest -UseBasicParsing -Uri 'https://claude.ai/install.ps1' -OutFile $installer
        & $installer
    } catch {
        Write-Host "Claude Code didn't install: $($_.Exception.Message)" -ForegroundColor Red
        exit 1
    } finally {
        Remove-Item -LiteralPath $installer -Force -ErrorAction SilentlyContinue
    }
    $claude = Find-Claude
    if (-not $claude) { Write-Host "Claude Code didn't install: see the messages above." -ForegroundColor Red; exit 1 }
}

# On the PATH for good (the user's, as it was written: %...% kept), unless it's there already
$bin = Split-Path -Parent $claude
$machinePath = [Environment]::GetEnvironmentVariable('Path', 'Machine')
$environment = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey('Environment')
$userPath = [string]$environment.GetValue('Path', '', 'DoNotExpandEnvironmentNames')
$listed = @(($userPath + ';' + $machinePath) -split ';' | ForEach-Object { [Environment]::ExpandEnvironmentVariables($_).TrimEnd('\') })
$pathAdded = $false
if ($listed -notcontains $bin.TrimEnd('\')) {
    $kind = if ($userPath) { $environment.GetValueKind('Path') } else { [Microsoft.Win32.RegistryValueKind]::ExpandString }
    $environment.SetValue('Path', (@($userPath.TrimEnd(';'), $bin) | Where-Object { $_ }) -join ';', $kind)
    # Setting a variable through .NET tells Windows the environment changed (new windows then see it)
    [Environment]::SetEnvironmentVariable('HACOAP_SETUP_REFRESH', '1', 'User')
    [Environment]::SetEnvironmentVariable('HACOAP_SETUP_REFRESH', $null, 'User')
    $pathAdded = $true
    Write-Host "Added $bin to your PATH."
}
$environment.Close()

Write-Host 'Adding the fleet (ha-coap) to Claude Code...'
$ErrorActionPreference = 'Continue'
& $claude mcp remove --scope user ha-coap *> $null   # an earlier key, if any
& $claude mcp add --transport http --scope user ha-coap $url --header "Authorization: Bearer $key"
if ($LASTEXITCODE -ne 0) { Write-Host "Claude Code couldn't add the fleet: see the message above." -ForegroundColor Red; exit 1 }

Write-Host "Checking that the fleet answers at $url ..."
$body = '__INITIALIZE__'
try {
    $headers = @{ Authorization = "Bearer $key"; Accept = 'application/json, text/event-stream' }
    Invoke-WebRequest -UseBasicParsing -Method Post -Uri $url -Body $body -ContentType 'application/json' -TimeoutSec 15 -Headers $headers | Out-Null
    Write-Host 'The fleet answers: all set.' -ForegroundColor Green
} catch {
    $status = 0
    if ($_.Exception.Response) { $status = [int]$_.Exception.Response.StatusCode }
    if ($status -eq 403) {
        Write-Host "The fleet refused the key: it was revoked, or this computer's network isn't one chosen in the app (Settings, Phone & other devices)." -ForegroundColor Yellow
    } elseif ($status) {
        Write-Host "The fleet answered with an error ($status)." -ForegroundColor Yellow
    } else {
        Write-Host "No answer from $url : is this computer on the home network, or on ZeroTier?" -ForegroundColor Yellow
    }
    Write-Host 'Claude Code is set up all the same: it reaches the fleet once that is sorted.' -ForegroundColor Yellow
}
Write-Host ''
Write-Host 'Done. Start a new Claude Code conversation (in VS Code, or claude in a new terminal) and type /mcp: ha-coap is in the list.'
Write-Host 'Then ask about your plants: "Which plants need water?"'
if ($pathAdded) { Write-Host 'New terminals find the claude command now; for the ones in VS Code, quit VS Code and open it again.' }
exit 0
`;

// Mac and Linux: run with sh in a terminal (a downloaded file can't be opened with a double click)
const UNIX = String.raw`#!/bin/sh
# Sets up Claude Code on this computer for the ha-coap plant fleet: installs Claude Code if it isn't
# there, puts it on the PATH, adds the fleet's MCP server (ha-coap) with its key, and checks that the
# fleet answers. Made by the ha-coap fleet manager (Settings, AI assistant). Run it in a terminal:
#   sh ~/Downloads/ha-coap-claude-setup.sh
# It deletes itself when done, as it holds the key.
URL='__URL__'
KEY='__KEY__'
echo "Setting up Claude Code for the ha-coap plant fleet"

find_claude() {
  if command -v claude >/dev/null 2>&1; then command -v claude
  elif [ -x "$HOME/.local/bin/claude" ]; then echo "$HOME/.local/bin/claude"
  fi
}

CLAUDE=$(find_claude)
if [ -n "$CLAUDE" ]; then
  echo "Claude Code is installed already: $CLAUDE"
else
  echo "Installing Claude Code (Anthropic's installer, from claude.ai)..."
  curl -fsSL https://claude.ai/install.sh | bash
  CLAUDE=$(find_claude)
  if [ -z "$CLAUDE" ]; then echo "Claude Code didn't install: see the messages above."; exit 1; fi
fi

# On the PATH for good (the shell's startup file), unless it's there already
BIN=$(dirname "$CLAUDE")
PATH_ADDED=
case ":$PATH:" in
  *":$BIN:"*) ;;
  *)
    case "$SHELL" in
      */zsh) RC="$HOME/.zshrc" ;;
      */bash) RC="$HOME/.bashrc" ;;
      *) RC="$HOME/.profile" ;;
    esac
    if ! grep -qsF "$BIN" "$RC"; then
      printf '\n# Claude Code (added by the ha-coap setup)\nexport PATH="%s:$PATH"\n' "$BIN" >> "$RC"
      PATH_ADDED=1
      echo "Added $BIN to your PATH (in $RC)."
    fi
    ;;
esac

echo "Adding the fleet (ha-coap) to Claude Code..."
"$CLAUDE" mcp remove --scope user ha-coap >/dev/null 2>&1   # an earlier key, if any
if ! "$CLAUDE" mcp add --transport http --scope user ha-coap "$URL" --header "Authorization: Bearer $KEY"; then
  echo "Claude Code couldn't add the fleet: see the message above."
  exit 1
fi

if command -v curl >/dev/null 2>&1; then
  echo "Checking that the fleet answers at $URL ..."
  CODE=$(curl -s -o /dev/null -w '%{http_code}' -m 15 -X POST "$URL" -H "Authorization: Bearer $KEY" \
    -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' -d '__INITIALIZE__')
  case "$CODE" in
    200) echo "The fleet answers: all set." ;;
    403) echo "The fleet refused the key: it was revoked, or this computer's network isn't one chosen in the app (Settings, Phone & other devices)." ;;
    000) echo "No answer from $URL: is this computer on the home network, or on ZeroTier?" ;;
    *) echo "The fleet answered with an error ($CODE)." ;;
  esac
  if [ "$CODE" != 200 ]; then echo "Claude Code is set up all the same: it reaches the fleet once that is sorted."; fi
else
  echo "(No curl here to check that the fleet answers: in Claude Code, /mcp shows it.)"
fi
rm -f -- "$0"
echo
echo "Done. Start a new Claude Code conversation (claude, in a new terminal) and type /mcp: ha-coap is in the list."
echo 'Then ask about your plants: "Which plants need water?"'
if [ -n "$PATH_ADDED" ]; then echo "New terminals find the claude command now."; fi
`;

function fill(template, url, key) {
  return template.split('__URL__').join(url).split('__KEY__').join(key).split('__INITIALIZE__').join(INITIALIZE);
}

export const windowsSetup = (url, key) => fill(WINDOWS, url, key).replace(/\r?\n/g, '\r\n');
export const unixSetup = (url, key) => fill(UNIX, url, key).replace(/\r\n/g, '\n');   // CRLF, from a Windows checkout, breaks sh
export const SETUP_NAME = `${NAME}-claude-setup`;
