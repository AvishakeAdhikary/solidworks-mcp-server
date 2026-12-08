# SolidWorks MCP server installer for Windows.
#
#   powershell -ExecutionPolicy ByPass -c "irm https://raw.githubusercontent.com/AvishakeAdhikary/solidworks-mcp-server/main/scripts/install.ps1 | iex"
#
# Installs uv if missing, fetches the server into %LOCALAPPDATA%\solidworks-mcp\server,
# runs `uv sync`, then `solidworks-mcp install`, which asks for the scope
# (global / project / local) and the MCP clients to register. Safe to re-run: it
# updates the checkout and the client entries in place.
#
# Environment (all optional):
#   SOLIDWORKS_MCP_HOME         install directory
#   SOLIDWORKS_MCP_REF          branch or tag to install (default: main)
#   SOLIDWORKS_MCP_SOURCE       local checkout to copy instead of downloading (CI)
#   SOLIDWORKS_MCP_SCOPE        global | project | local   (skips the question)
#   SOLIDWORKS_MCP_CLIENTS      comma list, 'all' or 'detected'
#   SOLIDWORKS_MCP_PROJECT_DIR  project directory for project/local scope
#   SOLIDWORKS_MCP_YES          1 = never prompt; use defaults
#   SOLIDWORKS_MCP_NO_REGISTER  1 = install only; do not register clients

function Install-SolidWorksMcp {
    [CmdletBinding()]
    param()

    $ErrorActionPreference = 'Stop'
    $ProgressPreference = 'SilentlyContinue'
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

    $repo = 'https://github.com/AvishakeAdhikary/solidworks-mcp-server'
    $ref = if ($env:SOLIDWORKS_MCP_REF) { $env:SOLIDWORKS_MCP_REF } else { 'main' }
    $target = if ($env:SOLIDWORKS_MCP_HOME) { $env:SOLIDWORKS_MCP_HOME } else { Join-Path $env:LOCALAPPDATA 'solidworks-mcp\server' }

    if ($PSVersionTable.PSVersion.Major -ge 6 -and -not $IsWindows) {
        Write-Warning 'This is the Windows installer. On Linux, macOS or WSL use scripts/install.sh.'
        return
    }

    Write-Host 'SolidWorks MCP server installer' -ForegroundColor Cyan
    Write-Host "  install directory: $target"

    # 1. uv ------------------------------------------------------------------
    if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
        Write-Host 'Installing uv (https://astral.sh/uv) ...'
        Invoke-RestMethod -Uri 'https://astral.sh/uv/install.ps1' | Invoke-Expression
        # The uv installer honours XDG_BIN_HOME, then ~\.local\bin (older releases: ~\.cargo\bin).
        $candidates = @($env:XDG_BIN_HOME, (Join-Path $env:USERPROFILE '.local\bin'), (Join-Path $HOME '.local\bin'),
            (Join-Path $env:USERPROFILE '.cargo\bin'))
        foreach ($dir in $candidates) {
            if ($dir -and (Test-Path $dir) -and ($env:Path -notlike "*$dir*")) { $env:Path = "$dir;$env:Path" }
        }
        if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
            throw 'uv was installed but is not on PATH. Open a new terminal and run this installer again.'
        }
    }

    # 2. Server files ----------------------------------------------------------
    $parent = Split-Path -Parent $target
    if (-not (Test-Path $parent)) { New-Item -ItemType Directory -Force -Path $parent | Out-Null }

    if ($env:SOLIDWORKS_MCP_SOURCE) {
        Write-Host "Copying $env:SOLIDWORKS_MCP_SOURCE ..."
        Copy-Tree -From $env:SOLIDWORKS_MCP_SOURCE -To $target
    }
    elseif (Get-Command git -ErrorAction SilentlyContinue) {
        if (Test-Path (Join-Path $target '.git')) {
            Write-Host "Updating $target ($ref) ..."
            Invoke-Native git -C $target fetch --quiet --depth 1 origin $ref
            Invoke-Native git -C $target checkout --quiet --force FETCH_HEAD
        }
        else {
            if (Test-Path $target) {
                throw "$target exists but is not a git checkout. Remove it or set SOLIDWORKS_MCP_HOME."
            }
            Write-Host "Cloning $repo ($ref) ..."
            Invoke-Native git clone --quiet --depth 1 --branch $ref "$repo.git" $target
        }
    }
    else {
        $tmp = Join-Path ([IO.Path]::GetTempPath()) ("solidworks-mcp-" + [Guid]::NewGuid().ToString('N'))
        New-Item -ItemType Directory -Path $tmp | Out-Null
        try {
            $zip = Join-Path $tmp 'src.zip'
            Write-Host "Downloading $repo ($ref) ..."
            Invoke-WebRequest -UseBasicParsing -Uri "$repo/archive/$ref.zip" -OutFile $zip
            Expand-Archive -Path $zip -DestinationPath $tmp
            $root = Get-ChildItem -Path $tmp -Directory | Select-Object -First 1
            Copy-Tree -From $root.FullName -To $target
        }
        finally {
            Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue
        }
    }

    # 3. Environment (uv provisions Python itself) -----------------------------
    Write-Host 'Syncing the environment (uv sync) ...'
    Invoke-Native uv sync --quiet --locked --no-dev --project $target

    # 4. Register with MCP clients (prompts for scope and clients) ------------
    if ($env:SOLIDWORKS_MCP_NO_REGISTER -eq '1') {
        Write-Host "Installed. Register later with: uv run --project `"$target`" solidworks-mcp install"
        return
    }
    Invoke-Native uv run --quiet --no-sync --project $target solidworks-mcp install
}

function Invoke-Native {
    # Run a native command and fail on a non-zero exit code (PowerShell 5.1 has no
    # $PSNativeCommandUseErrorActionPreference).
    $exe = $args[0]
    $rest = @()
    if ($args.Count -gt 1) { $rest = $args[1..($args.Count - 1)] }
    & $exe @rest
    if ($LASTEXITCODE -ne 0) { throw "'$exe $($rest -join ' ')' failed with exit code $LASTEXITCODE." }
}

function Copy-Tree {
    # Mirror a source tree into the install directory, keeping its .venv.
    param([Parameter(Mandatory)] [string] $From, [Parameter(Mandatory)] [string] $To)
    & robocopy $From $To /MIR /NFL /NDL /NJH /NJS /NP /XD .git .venv __pycache__ .pytest_cache .ruff_cache | Out-Null
    # robocopy: 0-7 are success codes, 8+ are failures.
    if ($LASTEXITCODE -ge 8) { throw "Copying $From to $To failed (robocopy exit code $LASTEXITCODE)." }
}

Install-SolidWorksMcp
