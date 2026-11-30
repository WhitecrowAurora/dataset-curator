@echo off
rem ===========================================================================
rem  Build a .zip that can be handed to another machine.
rem
rem  This is a WHITELIST packer: only the things listed below go in. Anything
rem  new in the repo is ignored until it is added here -- that is deliberate.
rem  models\ is 42GB and work\ run\ node_modules are junk for the receiver, and
rem  a blacklist would need updating every time one of those grows a new folder.
rem
rem  Requires Python to generate the standalone worker (env\python preferred).
rem  Default also builds UI/desktop with Node.js and .NET SDK; -NoBuild reuses them.
rem  Usage:
rem    pack-dist.bat                    zip without env\python (~60MB)
rem    pack-dist.bat -WithEnv           zip with a pruned env\python
rem    pack-dist.bat -WithLlama         include runtime\llama.cpp (~743MB)
rem    pack-dist.bat -NoTests           skip tests\ (smaller, no self-check)
rem    pack-dist.bat -NoBuild           reuse existing UI and desktop builds
rem    pack-dist.bat -Out D:\x.zip      explicit output path
rem
rem  Why llama.cpp is NOT included by default: it is downloaded by install.bat
rem  (same code as the web button) and it is 743MB, of which 570MB would be
rem  wasted -- the CUDA build is tied to the receiver's driver. Ship it only
rem  when the target machine has no internet, or when you must pin the exact
rem  build. Neither .download nor the legacy _dl download cache is copied.
rem
rem  What IS always included: vendor\llama-convert (~2MB, pure Python). That is
rem  llama.cpp's convert_hf_to_gguf.py + conversion\ + gguf-py\, i.e. the script
rem  behind "local quantization". Bundling it means the receiver never has to
rem  pull a 37MB source tarball from GitHub just to turn safetensors into GGUF.
rem
rem  -WithEnv refuses to run while env\python still holds torch: that would
rem  produce a 4GB zip. Run prune-env.bat -Apply first, or drop -WithEnv.
rem
rem  NOTE: keep this file pure ASCII. cmd.exe reads batch files with the active
rem  code page; Chinese text here turns into mis-aligned lines and fragments of
rem  comments get executed as commands. Chinese belongs in the docs.
rem ===========================================================================
setlocal EnableExtensions DisableDelayedExpansion

cd /d "%~dp0"
set "ROOT=%CD%"

set "WITHENV=0"
set "WITHLLAMA=0"
set "TESTS=1"
set "NOBUILD=0"
set "OUT="

:parse
if "%~1"=="" goto parsed
if /i "%~1"=="-WithEnv" (
    set "WITHENV=1"
    shift
    goto parse
)
if /i "%~1"=="-WithLlama" (
    set "WITHLLAMA=1"
    shift
    goto parse
)
if /i "%~1"=="-NoTests" (
    set "TESTS=0"
    shift
    goto parse
)
if /i "%~1"=="-NoBuild" (
    set "NOBUILD=1"
    shift
    goto parse
)
if /i "%~1"=="-Out" goto parse_out
if /i "%~1"=="-h" goto usage
if /i "%~1"=="--help" goto usage
echo [ERROR] unknown argument: %~1
echo         Run "pack-dist.bat -h" for usage.
exit /b 1

rem -Out is handled at a label, NOT inside an "if (...)" block: inside a block
rem `%~1` is expanded once when the block is parsed, so the `shift` above has
rem no effect and OUT ends up being the literal string "-Out". Symptom: the
rem zip is named "-Out" and tar fails with "Can't specify both -u and -c".
:parse_out
shift
if "%~1"=="" (
    echo [ERROR] -Out needs a path.
    exit /b 1
)
set "OUT=%~1"
shift
goto parse

:parsed

rem ---------------------------------------------------------------- preflight
if not exist "%ROOT%\tagger\cli.py" (
    echo [ERROR] %ROOT% does not look like the repo ^(tagger\cli.py missing^).
    exit /b 1
)
if not exist "%ROOT%\install.bat" (
    echo [ERROR] install.bat missing - that file is what the receiver runs.
    exit /b 1
)
rem A release must contain the current UI and desktop sources. Python-only
rem updates may explicitly reuse previously built assets with -NoBuild.
if "%NOBUILD%"=="0" (
    powershell -NoProfile -ExecutionPolicy Bypass -File "%ROOT%\desktop\build.ps1" -SingleFile -SelfContained
    if errorlevel 1 (
        echo [ERROR] building release assets failed. No package was created.
        exit /b 1
    )
)
rem No UI dist means the receiver gets a blank "frontend not built" page, and
rem they probably have no Node to build it with. Stop instead of shipping that.
if not exist "%ROOT%\tagger\web\ui\dist\index.html" (
    echo [ERROR] tagger\web\ui\dist\index.html is missing.
    echo         Build the frontend first:  cd tagger\web\ui ^&^& npm run build
    exit /b 1
)
rem vendor\llama-convert is the built-in GGUF convert script (llama.cpp's
rem convert_hf_to_gguf.py + conversion\ + gguf-py\, ~2MB of pure Python). It is
rem what makes "local quantization" work offline: without it the receiver's
rem first convert goes to GitHub for a 37MB source tarball, and that download is
rem exactly the step that stalls at 8/37 MB on many networks. 2MB is nothing --
rem refuse to ship a package where it silently went missing.
if not exist "%ROOT%\vendor\llama-convert\convert_hf_to_gguf.py" (
    echo [ERROR] vendor\llama-convert\convert_hf_to_gguf.py is missing.
    echo         Local quantization would fall back to downloading 37MB.
    echo         Restore that folder from the repo, then pack again.
    exit /b 1
)
rem And the reverse: a full node_modules is 121MB of build-time junk.
if "%WITHENV%"=="1" (
    if exist "%ROOT%\env\python\Lib\site-packages\torch" (
        echo [ERROR] env\python still contains torch - the zip would be ~4GB.
        echo         Prune it first:  prune-env.bat -Apply -StripBytecode
        echo         Or pack without it:  pack-dist.bat
        exit /b 1
    )
)

rem ---------------------------------------------------------------- output path
if defined OUT goto output_ready
for /f "delims=" %%t in ('powershell -NoProfile -Command "Get-Date -Format yyyyMMdd-HHmm"') do set "STAMP=%%t"
set "OUT=%ROOT%\dist\tagger-%STAMP%.zip"
:output_ready
set "NAME=tagger"
for %%F in ("%OUT%") do (
    set "OUTDIR=%%~dpF"
    set "NAME=%%~nF"
)
if not exist "%OUTDIR%" mkdir "%OUTDIR%"

rem ---------------------------------------------------------------- staging
set "STAGE_ID="
for /f %%I in ('powershell -NoProfile -Command "[guid]::NewGuid().ToString('N')"') do set "STAGE_ID=%%I"
if not defined STAGE_ID exit /b 1
set "TMPBASE=%TEMP%\tagger-pack-%STAGE_ID%"
set "STAGE=%TMPBASE%\%NAME%"
mkdir "%STAGE%" 2>nul
if errorlevel 1 (
    echo [ERROR] cannot create staging dir %STAGE%
    exit /b 1
)

echo.
echo  [pack] repo : %ROOT%
echo  [pack] zip  : %OUT%
echo.

rem ---------------------------------------------------------------- copy
rem robocopy returns 0-7 on success (1 just means "files copied"), 8+ is an
rem error. Each call is checked for the 8+ case only.
robocopy "%ROOT%\tagger" "%STAGE%\tagger" /E /XD node_modules __pycache__ dist.bak .vite /XF *.pyc /NFL /NDL /NJH /NJS /NP >nul
if errorlevel 8 goto copy_failed
set "CLIENT_BUILD="
for /f "delims=" %%t in ('powershell -NoProfile -Command "[DateTime]::UtcNow.ToString('yyyyMMdd.HHmmssfff', [Globalization.CultureInfo]::InvariantCulture)"') do set "CLIENT_BUILD=%%t"
if not defined CLIENT_BUILD goto copy_failed
> "%STAGE%\tagger\_build.txt" echo %CLIENT_BUILD% || goto copy_failed

mkdir "%STAGE%\devtools"
for %%F in (setup_embedded_env.ps1 embedded-env.md) do (
    copy /y "%ROOT%\devtools\%%F" "%STAGE%\devtools\%%F" >nul || goto copy_failed
)
robocopy "%ROOT%\devtools\release" "%STAGE%\devtools\release" /E /XD __pycache__ /XF *.pyc /NFL /NDL /NJH /NJS /NP >nul
if errorlevel 8 goto copy_failed

rem MCP server for the receiver's own AI assistant. Pure stdlib Python, so it
rem needs no extra wheels in install.bat -- just ship the folder.
robocopy "%ROOT%\mcp" "%STAGE%\mcp" /E /XD __pycache__ /XF *.pyc /NFL /NDL /NJH /NJS /NP >nul
if errorlevel 8 goto copy_failed

rem Only the built-in tier config is distributed. Other configs contain user
rem settings, model directories, provider keys or HF credentials.
mkdir "%STAGE%\configs"
copy /y "%ROOT%\configs\tiers.yaml" "%STAGE%\configs\tiers.yaml" >nul || goto copy_failed

rem The fixed training tokenizer is needed before every NL job, even for remote
rem inference. Only its vocabulary, configuration, template and provenance ship.
set "TOKENIZER=models\text\qwen3.5-0.8b"
mkdir "%STAGE%\%TOKENIZER%"
for %%F in (tokenizer.json tokenizer_config.json chat_template.jinja source.json) do (
    copy /y "%ROOT%\%TOKENIZER%\%%F" "%STAGE%\%TOKENIZER%\%%F" >nul || goto copy_failed
)

rem NL prompt presets: prompt\*.json, one file per preset. The FILE NAME is what
rem the "new job" page shows in its dropdown (Chinese names included). Ships with
rem OUR files -- unlike configs\models.json this is not per-machine state: the
rem built-in snapshot is the only thing a fresh install has to pick besides the
rem generated prompt, so shipping it is what makes the feature discoverable.
rem A receiver who edited a preset keeps the edits until a new package lands.
if exist "%ROOT%\prompt" (
    robocopy "%ROOT%\prompt" "%STAGE%\prompt" /E /XF *.tmp *.log /NFL /NDL /NJH /NJS /NP >nul
    if errorlevel 8 goto copy_failed
    if not exist "%STAGE%\prompt\*.json" (
        echo  [pack] WARNING: prompt\ has no .json preset, so the dropdown will
        echo         only offer the built-in generated prompt.
    )
) else (
    echo  [pack] WARNING: prompt\ is missing, the receiver gets no presets.
)

rem prompts\*.md are the RULE files (tag / caption / on-image text / dense retry),
rem read by tagger\prompt_rules.py. Missing them is silent: the client falls back
rem to the built-in rules, which carry no on-image-text clause and no dense-retry
rem wording -- so on text-heavy shards the model transcribes every small label as
rem a tag, blows max_tokens in the TAGS block and never gets to write a caption.
rem That shipped as "almost every image in that pack failed on truncation" on
rem 2026-11-13; this block is the fix. Not to be confused with prompt\ above
rem -- that one is the JSON presets for the NL prompt dropdown, both must ship.
rem NOTE: no parentheses inside these echo lines. A stray ) closes the enclosing
rem block early and cmd dies with ". was unexpected at this time", which looks
rem nothing like an echo problem.
if exist "%ROOT%\prompts" (
    robocopy "%ROOT%\prompts" "%STAGE%\prompts" /E /XF *.tmp *.log /NFL /NDL /NJH /NJS /NP >nul
    if errorlevel 8 goto copy_failed
    if not exist "%STAGE%\prompts\*.md" (
        echo  [pack] WARNING: prompts\ has no .md rule file. Receivers would run on
        echo         the built-in rules, which carry no on-image-text clause and no
        echo         dense-retry wording.
    )
) else (
    echo  [pack] WARNING: prompts\ is missing. Receivers get built-in rules only.
)

rem desktop\ is source only: bin\ and obj\ hold last build's intermediate
rem output and would add tens of MB for nothing.
robocopy "%ROOT%\desktop" "%STAGE%\desktop" /E /XD bin obj .vs /XF *.user /NFL /NDL /NJH /NJS /NP >nul
if errorlevel 8 goto copy_failed

if "%TESTS%"=="1" (
    robocopy "%ROOT%\tests" "%STAGE%\tests" /E /XD __pycache__ /XF *.pyc /NFL /NDL /NJH /NJS /NP >nul
    if errorlevel 8 goto copy_failed
)

rem Built-in GGUF convert script: independent of -WithLlama, because this is
rem three .py folders (~2MB), not the 743MB CUDA build. It lets "local
rem quantization" run on first click without fetching llama.cpp sources.
robocopy "%ROOT%\vendor\llama-convert" "%STAGE%\vendor\llama-convert" /E /XD __pycache__ /XF *.pyc /NFL /NDL /NJH /NJS /NP >nul
if errorlevel 8 goto copy_failed

rem Initialization payload: the embeddable interpreter + pip wheel. Without
rem these install.bat has nothing to unzip, and the receiver cannot install.
robocopy "%ROOT%\env\initialization" "%STAGE%\env\initialization" /E /NFL /NDL /NJH /NJS /NP >nul
if errorlevel 8 goto copy_failed
for %%F in (python-*-embed-amd64.zip pip-*.whl python-3.12.9-dev-amd64.zip) do (
    if not exist "%STAGE%\env\initialization\%%F" (
        echo [ERROR] Missing Windows installer input: env\initialization\%%F
        goto payload_failed
    )
)

if "%WITHENV%"=="1" (
    echo  [pack] including env\python ^(already pruned^)
    robocopy "%ROOT%\env\python" "%STAGE%\env\python" /E /XD __pycache__ /XF *.pyc /NFL /NDL /NJH /NJS /NP >nul
    if errorlevel 8 goto copy_failed
)

rem Optional: the llama.cpp build. Off by default because install.bat normally
rem fetches it and because the CUDA DLLs are driver-specific. .download\ holds
rem the raw zips (~570MB of pure waste) so it is always excluded.
if "%WITHLLAMA%"=="1" (
    echo  [pack] including runtime\llama.cpp
    robocopy "%ROOT%\runtime\llama.cpp" "%STAGE%\runtime\llama.cpp" /E /XD .download _dl /NFL /NDL /NJH /NJS /NP >nul
    if errorlevel 8 goto copy_failed
)

rem Explicit per-file copies: a missing launcher or installer must not yield a successful zip.
for %%F in (install.bat install.sh tagger.cmd tagger.sh run-web.cmd run-web.sh requirements-embedded.txt requirements-tag.txt pyproject.toml prune-env.bat pack-dist.bat pack-readme.txt agent.md) do (
    copy /y "%ROOT%\%%F" "%STAGE%\%%F" >nul || goto copy_failed
)
copy /y "%STAGE%\pack-readme.txt" "%STAGE%\README-FIRST.txt" >nul || goto copy_failed

rem Generate worker from the same sources; relocate only the staged environment.
set "PAYLOAD_ARGS="
if "%WITHENV%"=="1" set "PAYLOAD_ARGS=-WithEnv"
if "%WITHLLAMA%"=="1" set "PAYLOAD_ARGS=%PAYLOAD_ARGS% -WithLlama"
powershell -NoProfile -ExecutionPolicy Bypass -File "%ROOT%\devtools\release\prepare_payload.ps1" -Stage "%STAGE%" %PAYLOAD_ARGS%
if errorlevel 1 goto payload_failed

rem tmp\ is this machine's scratch (extracted archives, sqlite spills, child
rem process caches -- see tagger\tmpdir.py). It is recreated on first use, so
rem shipping it only adds whatever junk happened to be lying around.
rem tmp is outside the whitelist and is never staged.

rem ---------------------------------------------------------------- zip
echo  [pack] compressing...
rem Explicit UTF-8 ZIP names keep Chinese prompt names portable.
powershell -NoProfile -ExecutionPolicy Bypass -File "%ROOT%\devtools\release\create_archive.ps1" -Stage "%STAGE%" -OutputPath "%OUT%"
if errorlevel 1 goto zip_failed

echo.
echo  [pack] top level:
for /d %%D in ("%STAGE%\*") do echo         %%~nxD\
for %%F in ("%STAGE%\*") do echo         %%~nxF

echo.
echo  [pack] done: %OUT%
for %%F in ("%OUT%") do echo  [pack] size: %%~zF bytes

if "%WITHENV%"=="0" (
    echo.
    echo  [pack] No env\python in this zip: the receiver runs install.bat first,
    echo         which downloads dependencies ^(needs a network connection^).
)

call :archive_stage
if errorlevel 1 exit /b 1
echo.
echo  [pack] hand this file to the other machine, then:
echo            1. unzip anywhere outside Program Files
echo            2. run install.bat once
echo            3. double-click Tagger.Shell.exe
echo.
endlocal
exit /b 0

rem ---------------------------------------------------------------- errors
:copy_failed
echo.
echo  [ERROR] copying files into the staging dir failed.
echo          Check free space on %TEMP%, or an antivirus blocking robocopy.
call :archive_stage
endlocal
exit /b 1

:zip_failed
echo.
echo  [ERROR] compression failed.
call :archive_stage
endlocal
exit /b 1

:payload_failed
echo.
echo  [ERROR] preparing the distribution payload failed.
call :archive_stage
endlocal
exit /b 1

:archive_stage
powershell -NoProfile -ExecutionPolicy Bypass -File "%ROOT%\devtools\release\archive_stage.ps1" -Stage "%TMPBASE%"
exit /b %errorlevel%

:usage
echo.
echo  Build a .zip for another machine.
echo.
echo    pack-dist.bat                    zip without env\python (~60MB)
echo    pack-dist.bat -WithEnv           zip with a pruned env\python
echo    pack-dist.bat -WithLlama         include runtime\llama.cpp (~743MB)
echo    pack-dist.bat -NoTests           skip tests\
echo    pack-dist.bat -NoBuild           reuse existing UI and desktop builds
echo    pack-dist.bat -Out D:\x.zip      explicit output path
echo.
echo  Default builds the Web UI and desktop shell first ^(Node.js and .NET SDK required^).
echo  For Python-only updates, use -NoBuild after verifying the existing builds.
echo.
echo   Always included: vendor\llama-convert (GGUF convert script, ~2MB)
echo                    prompt\ (NL prompt presets, one .json per preset)
echo                    prompts\ (annotation rules)
echo                    models\text\qwen3.5-0.8b (training tokenizer only)
echo                    worker.py and worker-sources.json (generated from source)
echo.
echo  Always excluded: model weights, work\ run\ tmp\ .pytest_cache node_modules
echo                   env\python\Lib\site-packages (unless pruned and -WithEnv)
echo                   runtime\llama.cpp download caches ^(.download and _dl^)
echo.
echo  llama.cpp is normally fetched by install.bat on the receiver.
echo  Use -WithLlama only for offline targets or to pin an exact build.
echo.
endlocal
exit /b 0
