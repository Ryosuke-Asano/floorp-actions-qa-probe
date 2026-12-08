Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

foreach ($name in 'QA_INSTALLER', 'QA_URL', 'QA_EVIDENCE', 'QA_WORK') {
    if ([string]::IsNullOrWhiteSpace([Environment]::GetEnvironmentVariable($name))) {
        throw "Missing required environment variable $name."
    }
}

$fixture = [Uri]$env:QA_URL
if (!$fixture.IsAbsoluteUri -or $fixture.Scheme -ne 'http' -or !$fixture.IsLoopback) {
    throw 'QA_URL must be an absolute loopback HTTP URL.'
}
if (!(Test-Path -LiteralPath $env:QA_INSTALLER -PathType Leaf)) {
    throw 'The Floorp installer at QA_INSTALLER is missing.'
}

$profilePath = Join-Path $env:QA_WORK 'profile'
$installPath = Join-Path $env:QA_WORK ('install-' + [Guid]::NewGuid().ToString('N'))
$browserPath = Join-Path $installPath 'floorp.exe'
$pageLoaded = Join-Path $env:QA_EVIDENCE 'page-loaded.json'
$click = Join-Path $env:QA_EVIDENCE 'click.json'
$screenshot = Join-Path $env:QA_EVIDENCE 'desktop.png'
New-Item -ItemType Directory -Path $profilePath, $env:QA_EVIDENCE -Force | Out-Null
foreach ($marker in $pageLoaded, $click, $screenshot) {
    if (Test-Path -LiteralPath $marker) {
        throw "Evidence already exists at $marker. Use an empty QA_EVIDENCE directory."
    }
}

Add-Type -AssemblyName System.Windows.Forms, System.Drawing
Add-Type -TypeDefinition @'
using System;
using System.ComponentModel;
using System.Runtime.InteropServices;

public static class FloorpQaDesktop
{
    [DllImport("user32.dll")]
    public static extern IntPtr GetForegroundWindow();

    [DllImport("user32.dll")]
    public static extern bool SetForegroundWindow(IntPtr window);

    [DllImport("user32.dll")]
    public static extern bool ShowWindowAsync(IntPtr window, int command);

    [StructLayout(LayoutKind.Sequential)]
    private struct MouseInput
    {
        public int X, Y;
        public uint MouseData, Flags, Time;
        public UIntPtr ExtraInfo;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct KeyboardInput
    {
        public ushort VirtualKey, ScanCode;
        public uint Flags, Time;
        public UIntPtr ExtraInfo;
    }

    [StructLayout(LayoutKind.Explicit)]
    private struct InputData
    {
        [FieldOffset(0)] public MouseInput Mouse;
        [FieldOffset(0)] public KeyboardInput Keyboard;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct Input
    {
        public uint Type;
        public InputData Data;
    }

    [DllImport("user32.dll", SetLastError = true)]
    private static extern uint SendInput(uint count, Input[] inputs, int inputSize);

    public static void PressKey(IntPtr window, ushort virtualKey)
    {
        if (GetForegroundWindow() != window)
            throw new InvalidOperationException("Floorp lost foreground focus before keyboard input.");

        const uint InputKeyboard = 1;
        const uint KeyUp = 2;
        Input[] inputs = new Input[2];
        inputs[0].Type = InputKeyboard;
        inputs[0].Data.Keyboard.VirtualKey = virtualKey;
        inputs[1] = inputs[0];
        inputs[1].Data.Keyboard.Flags = KeyUp;
        if (SendInput((uint)inputs.Length, inputs, Marshal.SizeOf(typeof(Input))) != inputs.Length)
            throw new Win32Exception(Marshal.GetLastWin32Error(), "SendInput did not inject both key events.");
    }
}
'@

function Get-ProbeBrowserProcess {
    Get-Process -Name 'floorp' -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $browserPath }
}

$installer = $null
$launcher = $null
$window = [IntPtr]::Zero
try {
    $session = (Get-Process -Id $PID).SessionId
    Write-Host "Windows input session $session (UserInteractive=$([Environment]::UserInteractive))."
    # NSIS expects the value alone to be quoted. The SFX passes the switches through to setup.exe.
    $installArguments = '-y /S /InstallDirectoryPath="{0}" /DesktopShortcut=false /DesktopLauncher=false /StartMenuShortcut=false /PrivateBrowsingShortcut=false /TaskbarShortcut=false /MaintenanceService=false /RegisterDefaultAgent=false' -f $installPath
    Write-Host 'Running the full Floorp installer in silent mode.'
    $installer = Start-Process -FilePath $env:QA_INSTALLER -ArgumentList $installArguments `
        -WorkingDirectory $env:QA_WORK -WindowStyle Hidden -PassThru
    if (!$installer.WaitForExit(120000)) {
        throw 'The Floorp installer did not exit within 120 seconds.'
    }
    if ($installer.ExitCode -ne 0 -or !(Test-Path -LiteralPath $browserPath -PathType Leaf)) {
        throw "Floorp installation failed (exit $($installer.ExitCode)). Expected executable at $browserPath."
    }

    Write-Host 'Launching Floorp with the isolated profile and loopback fixture.'
    $browserArguments = '-wait-for-browser -no-remote -profile "{0}" -url "{1}"' -f $profilePath, $fixture.AbsoluteUri
    $launcher = Start-Process -FilePath $browserPath -ArgumentList $browserArguments `
        -WorkingDirectory $installPath -WindowStyle Normal -PassThru

    $startup = [Diagnostics.Stopwatch]::StartNew()
    while ($startup.Elapsed.TotalSeconds -lt 60) {
        # The Windows launcher can create a separate process to host the visible browser.
        $browser = Get-ProbeBrowserProcess | Where-Object { $_.MainWindowHandle -ne [IntPtr]::Zero } | Select-Object -First 1
        if ($browser) {
            $window = $browser.MainWindowHandle
        }
        if ($window -ne [IntPtr]::Zero -and (Test-Path -LiteralPath $pageLoaded -PathType Leaf)) {
            break
        }
        if ($launcher.HasExited) {
            throw "Floorp exited before the fixture was ready (exit $($launcher.ExitCode))."
        }
        Start-Sleep -Milliseconds 250
    }
    if ($window -eq [IntPtr]::Zero -or !(Test-Path -LiteralPath $pageLoaded -PathType Leaf)) {
        throw "Floorp startup timed out after 60 seconds (window=$window, page-loaded.json=$(Test-Path -LiteralPath $pageLoaded -PathType Leaf))."
    }

    $maximize = 3
    [void][FloorpQaDesktop]::ShowWindowAsync($window, $maximize)
    for ($attempt = 0; $attempt -lt 10 -and [FloorpQaDesktop]::GetForegroundWindow() -ne $window; $attempt++) {
        [void][FloorpQaDesktop]::SetForegroundWindow($window)
        Start-Sleep -Milliseconds 250
    }
    if ([FloorpQaDesktop]::GetForegroundWindow() -ne $window) {
        throw "The fixture loaded, but Windows could not foreground Floorp window $window in session $session."
    }
    if (Test-Path -LiteralPath $click) {
        throw 'A click.json receipt appeared before Windows keyboard input.'
    }

    $enter = 0x0D
    $tab = 0x09
    Write-Host 'Sending Enter to the fixture autofocus button through Win32 SendInput.'
    [FloorpQaDesktop]::PressKey($window, $enter)
    for ($attempt = 0; $attempt -lt 24; $attempt++) {
        Start-Sleep -Milliseconds 250
        if (Test-Path -LiteralPath $click -PathType Leaf) {
            break
        }
        if ($attempt -eq 7) {
            Write-Host 'No activation after Enter. Trying Tab and Enter through Win32 SendInput.'
            [FloorpQaDesktop]::PressKey($window, $tab)
            [FloorpQaDesktop]::PressKey($window, $enter)
        }
    }
    if (!(Test-Path -LiteralPath $click -PathType Leaf)) {
        throw 'The fixture loaded, but no click.json arrived after Windows keyboard input.'
    }

    Start-Sleep -Milliseconds 500
    if ([FloorpQaDesktop]::GetForegroundWindow() -ne $window) {
        throw 'Floorp lost foreground focus before desktop capture.'
    }
    $bounds = [System.Windows.Forms.Screen]::FromHandle($window).Bounds
    $bitmap = [System.Drawing.Bitmap]::new($bounds.Width, $bounds.Height, [System.Drawing.Imaging.PixelFormat]::Format24bppRgb)
    try {
        $graphics = [System.Drawing.Graphics]::FromImage($bitmap)
        try {
            $graphics.CopyFromScreen($bounds.Location, [System.Drawing.Point]::Empty, $bounds.Size)
        } finally {
            $graphics.Dispose()
        }
        $bitmap.Save($screenshot, [System.Drawing.Imaging.ImageFormat]::Png)
    } finally {
        $bitmap.Dispose()
    }
    if (!(Test-Path -LiteralPath $screenshot -PathType Leaf)) {
        throw 'Desktop capture did not write desktop.png.'
    }
    Write-Host "Trusted fixture activation recorded. Captured $($bounds.Width)x$($bounds.Height) desktop.png."
} finally {
    if ($launcher) {
        $ownedBrowsers = @(Get-ProbeBrowserProcess)
        $ownedBrowsers | Stop-Process -Force -ErrorAction SilentlyContinue
        foreach ($ownedBrowser in $ownedBrowsers) {
            if (!$ownedBrowser.WaitForExit(5000)) {
                Write-Warning "Floorp process $($ownedBrowser.Id) still has not exited."
            }
            $ownedBrowser.Dispose()
        }
        $launcher.Dispose()
    }
    if ($installer) {
        if (!$installer.HasExited) {
            & "$env:SystemRoot\System32\taskkill.exe" /PID $installer.Id /T /F | Out-Null
            [void]$installer.WaitForExit(5000)
        }
        $installer.Dispose()
    }
}
