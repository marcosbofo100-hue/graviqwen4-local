# Gestor de un servicio supervisado: arranjo, detencion segura por arbol de
# procesos, captura de stdout/stderr a buffer en memoria y volcado a archivo.
#
# Diseno de detencion: el supervisor NO mata por nombre de proceso. Lanza cada
# servicio dentro de powershell.exe (wrapper) y detiene el arbol de
# descendientes verificado via Win32_Process (ParentProcessId), partiendo del
# PID del wrapper, para no matar procesos ajenos.
#
# Diseno de captura de logs: en PS 5.1 un scriptblock convertido a delegate NO
# crea un runspace al invocarse en un hilo del pool ("No hay ningun espacio de
# ejecucion disponible"), por lo que se descarto Task.Factory. En su lugar se
# usa StreamReader.ReadLineAsync() (no bloqueante, verificado) y el metodo
# PumpLogs() se sondea desde el bucle del UI.

try {
    Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;

public static class WinJobTracker {
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern IntPtr CreateJobObject(IntPtr lpJobAttributes, string lpName);

    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool SetInformationJobObject(IntPtr hJob, int JobObjectInfoClass, IntPtr lpJobObjectInfo, uint cbJobObjectInfoLength);

    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool AssignProcessToJobObject(IntPtr hJob, IntPtr hProcess);

    [StructLayout(LayoutKind.Sequential)]
    struct IO_COUNTERS {
        public ulong ReadOperationCount, WriteOperationCount, OtherOperationCount;
        public ulong ReadTransferCount, WriteTransferCount, OtherTransferCount;
    }

    [StructLayout(LayoutKind.Sequential)]
    struct JOBOBJECT_BASIC_LIMIT_INFORMATION {
        public long PerProcessUserTimeLimit;
        public long PerJobUserTimeLimit;
        public uint LimitFlags;
        public UIntPtr MinimumWorkingSetSize;
        public UIntPtr MaximumWorkingSetSize;
        public uint ActiveProcessLimit;
        public UIntPtr Affinity;
        public uint PriorityClass;
        public uint SchedulingClass;
    }

    [StructLayout(LayoutKind.Sequential)]
    struct JOBOBJECT_EXTENDED_LIMIT_INFORMATION {
        public JOBOBJECT_BASIC_LIMIT_INFORMATION BasicLimitInformation;
        public IO_COUNTERS IoInfo;
        public UIntPtr ProcessMemoryLimit;
        public UIntPtr JobMemoryLimit;
        public UIntPtr PeakProcessMemoryUsed;
        public UIntPtr PeakJobMemoryUsed;
    }

    static IntPtr _job = IntPtr.Zero;

    public static void Init() {
        if (_job != IntPtr.Zero) return;
        _job = CreateJobObject(IntPtr.Zero, null);
        if (_job == IntPtr.Zero) return;
        var info = new JOBOBJECT_EXTENDED_LIMIT_INFORMATION();
        info.BasicLimitInformation.LimitFlags = 0x2000; // JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        int size = Marshal.SizeOf(typeof(JOBOBJECT_EXTENDED_LIMIT_INFORMATION));
        IntPtr ptr = Marshal.AllocHGlobal(size);
        try {
            Marshal.StructureToPtr(info, ptr, false);
            SetInformationJobObject(_job, 9, ptr, (uint)size);
        } finally {
            Marshal.FreeHGlobal(ptr);
        }
    }

    public static void Attach(IntPtr processHandle) {
        if (_job == IntPtr.Zero) Init();
        if (_job != IntPtr.Zero && processHandle != IntPtr.Zero) {
            AssignProcessToJobObject(_job, processHandle);
        }
    }
}
"@ -ErrorAction SilentlyContinue
    $jt = "WinJobTracker" -as [type]
    if ($jt) { $jt::Init() }
} catch {}

class ServiceRunner {
    [string]$Name
    [string]$Description
    [string]$HealthUrl          # URL de salud opcional (vacia = solo proceso vivo)
    [scriptblock]$StartBlock    # Se ejecuta dentro del wrapper; lanza el servicio en primer plano
    [int]$MaxBufferLines = 2000

    [System.Diagnostics.Process]$Proc = $null
    [System.Collections.Concurrent.ConcurrentQueue[string]]$Buffer = $null
    [System.IO.StreamWriter]$LogWriter = $null
    [string]$TmpScriptPath = ""     # Ruta del script temporal lanzado al wrapper
    [string]$LogDir = ""            # Directorio de volcado de logs (lo fija el UI; $PSScriptRoot no existe dentro de clases)
    [System.Threading.Tasks.Task]$OutTask = $null   # ReadLineAsync de stdout pendiente
    [System.Threading.Tasks.Task]$ErrTask = $null   # ReadLineAsync de stderr pendiente
    [bool]$Wanted = $false          # El usuario quiere el servicio corriendo
    [bool]$Stopping = $false        # Evitar reinicios automaticos durante un stop manual
    [datetime]$StartedAt = [datetime]::MinValue
    [int]$Restarts = 0
    [int]$LastExitCode = -1
    [bool]$EverStarted = $false

    ServiceRunner([string]$name, [string]$description, [string]$healthUrl, [scriptblock]$startBlock) {
        $this.Name = $name
        $this.Description = $description
        $this.HealthUrl = $healthUrl
        $this.StartBlock = $startBlock
    }

    [bool]IsRunning() {
        if ($null -eq $this.Proc) { return $false }
        if ($this.Proc.HasExited) {
            try { $this.LastExitCode = [int]$this.Proc.ExitCode } catch {}
            return $false
        }
        return $true
    }

    [void]Start() {
        if ($this.IsRunning()) { return }
        $this.Buffer = [System.Collections.Concurrent.ConcurrentQueue[string]]::new()
        $this.Wanted = $true
        $this.Stopping = $false
        $this.EverStarted = $true
        $this.LastExitCode = -1
        $this.OpenLogFile()
        $this.Spawn()
    }

    [void]OpenLogFile() {
        try {
            if ([string]::IsNullOrWhiteSpace($this.LogDir)) { return }
            $dir = $this.LogDir
            if (-not (Test-Path $dir)) { [void](New-Item -ItemType Directory -Path $dir -Force) }
            $logPath = Join-Path $dir ("{0}.log" -f $this.Name)
            $this.LogWriter = New-Object System.IO.StreamWriter(
                $logPath, $true, [System.Text.Encoding]::UTF8)
            $this.LogWriter.AutoFlush = $false
        } catch {
            $this.LogWriter = $null
        }
    }

    [void]Spawn() {
        # Cada servicio vive dentro de su propio powershell.exe wrapper para
        # poder matar el arbol completo de forma segura al parar. El script
        # se pasa por un archivo temporal para evitar problemas de escapado.
        $sbText = "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8`r`n`$OutputEncoding = [System.Text.Encoding]::UTF8`r`n" + $this.StartBlock.ToString()
        $tmpScript = Join-Path ([System.IO.Path]::GetTempPath()) ("qwen4_svc_{0}.ps1" -f ([guid]::NewGuid().ToString("N")))
        [System.IO.File]::WriteAllText($tmpScript, $sbText, [System.Text.Encoding]::UTF8)
        $this.TmpScriptPath = $tmpScript

        $psi = New-Object System.Diagnostics.ProcessStartInfo
        $psi.FileName = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe"
        $psi.Arguments = "-NoProfile -ExecutionPolicy Bypass -File `"$tmpScript`""
        $psi.UseShellExecute = $false
        $psi.RedirectStandardInput = $true
        $psi.RedirectStandardOutput = $true
        $psi.RedirectStandardError = $true
        $psi.CreateNoWindow = $true
        $psi.StandardOutputEncoding = [System.Text.Encoding]::UTF8
        $psi.StandardErrorEncoding = [System.Text.Encoding]::UTF8

        $p = New-Object System.Diagnostics.Process
        $p.StartInfo = $psi
        [void]$p.Start()
        try { $p.StandardInput.Close() } catch {}
        try {
            $jt = "WinJobTracker" -as [type]
            if ($jt) { $jt::Attach($p.Handle) }
        } catch {}

        $this.Proc = $p
        $this.StartedAt = Get-Date
        $this.Restarts++

        # Inicia la lectura asincrona de ambos streams (no bloqueante). El UI
        # sondea con PumpLogs() en cada refresco; no se usan hilos ni runspaces.
        try { $this.OutTask = $p.StandardOutput.ReadLineAsync() } catch { $this.OutTask = $null }
        try { $this.ErrTask = $p.StandardError.ReadLineAsync() } catch { $this.ErrTask = $null }
    }

    [void]AppendLog([string]$text) {
        if ($null -eq $this.Buffer) { return }
        $this.Buffer.Enqueue($text)
        $discard = $null
        while ($this.Buffer.Count -gt $this.MaxBufferLines) {
            if (-not $this.Buffer.TryDequeue([ref]$discard)) { break }
        }
        if ($null -ne $this.LogWriter) {
            try { $this.LogWriter.WriteLine($text) } catch {}
        }
    }

    [void]PumpLogs() {
        # Drena las lineas ya disponibles de stdout y stderr sin bloquear.
        if ($null -eq $this.Proc) { return }

        # stdout (limitar lineas por ciclo para no congelar el refresco UI en rafagas)
        $countOut = 0
        while ($null -ne $this.OutTask -and $countOut -lt 200) {
            if (-not $this.OutTask.IsCompleted) { break }
            $line = $null
            try { $line = $this.OutTask.Result } catch { $this.OutTask = $null; break }
            if ($null -eq $line) { $this.OutTask = $null; break }   # EOF
            $this.AppendLog([string]$line)
            $countOut++
            try { $this.OutTask = $this.Proc.StandardOutput.ReadLineAsync() } catch { $this.OutTask = $null; break }
        }

        # stderr
        $countErr = 0
        while ($null -ne $this.ErrTask -and $countErr -lt 200) {
            if (-not $this.ErrTask.IsCompleted) { break }
            $line = $null
            try { $line = $this.ErrTask.Result } catch { $this.ErrTask = $null; break }
            if ($null -eq $line) { $this.ErrTask = $null; break }   # EOF
            $this.AppendLog("[err] $line")
            $countErr++
            try { $this.ErrTask = $this.Proc.StandardError.ReadLineAsync() } catch { $this.ErrTask = $null; break }
        }

        # Volcado periodico del archivo de log (PumpLogs se invoca ~cada 2s desde
        # el UI). AutoFlush=false evita I/O por cada linea, pero asi el .log queda
        # casi al dia y sobrevive a un cierre abrupto del supervisor.
        if ($null -ne $this.LogWriter) {
            try { $this.LogWriter.Flush() } catch {}
        }
    }

    [string[]]GetRecentLines([int]$count) {
        if ($null -eq $this.Buffer) { return @() }
        $all = $this.Buffer.ToArray()
        if ($all.Length -le $count) { return $all }
        return $all[($all.Length - $count)..($all.Length - 1)]
    }

    [int]GetListeningPid() {
        if ([string]::IsNullOrWhiteSpace($this.HealthUrl)) { return 0 }
        try {
            $port = ([Uri]$this.HealthUrl).Port
            $conn = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
            if ($conn) { return [int]$conn.OwningProcess }
        } catch {}
        return 0
    }

    [void]StopExternalOnPort() {
        $extPid = $this.GetListeningPid()
        if ($extPid -le 0) { return }
        try {
            $extProc = Get-CimInstance Win32_Process -Filter "ProcessId=$extPid" -ErrorAction SilentlyContinue
            if ($extProc -and ($extProc.CommandLine -match "llama-server|app\.main:app|uvicorn|vite")) {
                Stop-Process -Id $extPid -Force -ErrorAction SilentlyContinue
            }
        } catch {}
    }

    [void]Stop() {
        $this.Stopping = $true
        $this.Wanted = $false
        $this.OutTask = $null
        $this.ErrTask = $null
        if ($null -ne $this.Proc) {
            $target = $this.Proc
            if (-not $target.HasExited) {
                $this.KillTree($target.Id)
            }
            try { [void]$target.WaitForExit(5000) } catch {}
            $this.Proc = $null
        }
        # Si habia una instancia externa/huerfana reteniendo el puerto de este servicio, detenerla tambien
        $this.StopExternalOnPort()
        if ($null -ne $this.LogWriter) {
            try { $this.LogWriter.Flush(); $this.LogWriter.Dispose() } catch {}
            $this.LogWriter = $null
        }
        # Limpiar el script temporal de este servicio
        if ($this.TmpScriptPath -and (Test-Path $this.TmpScriptPath)) {
            try { Remove-Item $this.TmpScriptPath -Force -ErrorAction SilentlyContinue } catch {}
            $this.TmpScriptPath = ""
        }
    }

    [void]KillTree([int]$rootPid) {
        # Recoleccion BFS de descendientes usando ParentProcessId (verificado,
        # nunca matar por nombre de proceso).
        $parentOf = @{}
        try {
            foreach ($p in Get-CimInstance Win32_Process -ErrorAction SilentlyContinue) {
                $parentOf[[int]$p.ProcessId] = [int]$p.ParentProcessId
            }
        } catch { return }

        $tree = New-Object System.Collections.Generic.List[int]
        $queue = New-Object System.Collections.Generic.Queue[int]
        $queue.Enqueue($rootPid)
        while ($queue.Count -gt 0) {
            $cur = $queue.Dequeue()
            $tree.Add($cur)
            foreach ($kv in $parentOf.GetEnumerator()) {
                if ($kv.Value -eq $cur) { $queue.Enqueue($kv.Key) }
            }
        }
        # Matar de hojas a raiz
        for ($i = $tree.Count - 1; $i -ge 0; $i--) {
            $targetPid = $tree[$i]
            try {
                $child = Get-Process -Id $targetPid -ErrorAction SilentlyContinue
                if ($child) { Stop-Process -Id $targetPid -Force -ErrorAction SilentlyContinue }
            } catch {}
        }
    }

    [string]HealthStatus() {
        $runningNow = $this.IsRunning()
        if (-not $runningNow) {
            if ($this.Stopping -or -not $this.Wanted) {
                return "DETENIDO"
            }
        }
        if ([string]::IsNullOrWhiteSpace($this.HealthUrl)) {
            if ($runningNow) { return "ACTIVO" }
            if ($this.EverStarted -and $this.LastExitCode -gt 0) { return "MUERTO (exit $($this.LastExitCode))" }
            return "DETENIDO"
        }
        try {
            $uri = [Uri]$this.HealthUrl
            $tcp = New-Object System.Net.Sockets.TcpClient
            try {
                $ar = $tcp.BeginConnect($uri.Host, $uri.Port, $null, $null)
                if (-not $ar.AsyncWaitHandle.WaitOne(120, $false)) {
                    if ($runningNow) { return "INICIANDO" }
                    if ($this.EverStarted -and $this.LastExitCode -eq 0) { return "TERMINADO (ok)" }
                    if ($this.EverStarted -and $this.LastExitCode -ne -1) { return "MUERTO (exit $($this.LastExitCode))" }
                    return "DETENIDO"
                }
                $tcp.EndConnect($ar)
            } finally {
                $tcp.Dispose()
            }

            $req = [System.Net.HttpWebRequest]::Create($this.HealthUrl)
            $req.Proxy = $null
            $req.Timeout = 800
            $req.ReadWriteTimeout = 800
            $req.KeepAlive = $false
            $resp = $null
            try {
                $resp = [System.Net.HttpWebResponse]$req.GetResponse()
                $code = [int]$resp.StatusCode
                if ($code -eq 200) {
                    return $(if ($runningNow) { "SALUDABLE" } else { "EXTERNO (ON)" })
                }
                return "HTTP $code"
            } finally {
                if ($null -ne $resp) { $resp.Close() }
            }
        } catch [System.Net.WebException] {
            if ($null -ne $_.Exception.Response) {
                $code = [int]([System.Net.HttpWebResponse]$_.Exception.Response).StatusCode
                return "HTTP $code"
            }
            if ($runningNow) { return "INICIANDO" }
            if ($this.EverStarted -and $this.LastExitCode -eq 0) { return "TERMINADO (ok)" }
            if ($this.EverStarted -and $this.LastExitCode -ne -1) { return "MUERTO (exit $($this.LastExitCode))" }
            return "DETENIDO"
        } catch {
            if ($runningNow) { return "INICIANDO" }
            if ($this.EverStarted -and $this.LastExitCode -eq 0) { return "TERMINADO (ok)" }
            if ($this.EverStarted -and $this.LastExitCode -ne -1) { return "MUERTO (exit $($this.LastExitCode))" }
            return "DETENIDO"
        }
    }
}