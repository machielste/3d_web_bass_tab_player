# Native recording selection for the loopback app, without uploading the file.
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName System.Windows.Forms
[System.Windows.Forms.Application]::EnableVisualStyles()
$recordingDialog = [System.Windows.Forms.OpenFileDialog]::new()
$recordingDialog.Title = 'Choose a recording to transcribe'
$recordingDialog.Filter = 'Recordings (*.mp3;*.flac;*.wav;*.ogg;*.m4a)|*.mp3;*.flac;*.wav;*.ogg;*.m4a'
$recordingDialog.Multiselect = $false
try {
    $selectedRecording = ''
    if ($recordingDialog.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) {
        $selectedRecording = $recordingDialog.FileName
    }
    @{ path = $selectedRecording } | ConvertTo-Json -Compress
}
finally {
    $recordingDialog.Dispose()
}
