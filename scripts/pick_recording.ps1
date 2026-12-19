# Native recording or cover video selection for the loopback app, without uploading the file.
param([ValidateSet('recording', 'video')][string]$Kind = 'recording')
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName System.Windows.Forms
[System.Windows.Forms.Application]::EnableVisualStyles()
$recordingDialog = [System.Windows.Forms.OpenFileDialog]::new()
if ($Kind -eq 'video') {
    $recordingDialog.Title = 'Choose a cover video for Astra'
    $recordingDialog.Filter = 'Videos (*.mp4;*.mkv;*.webm;*.mov;*.m4v;*.avi)|*.mp4;*.mkv;*.webm;*.mov;*.m4v;*.avi'
}
else {
    $recordingDialog.Title = 'Choose a recording to transcribe'
    $recordingDialog.Filter = 'Recordings (*.mp3;*.flac;*.wav;*.ogg;*.m4a)|*.mp3;*.flac;*.wav;*.ogg;*.m4a'
}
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
