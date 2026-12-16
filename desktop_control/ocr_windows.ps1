# Read one PNG from the caller. Use only the local Windows OCR service.
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$streamType = [Windows.Storage.Streams.InMemoryRandomAccessStream,Windows.Storage.Streams,ContentType=WindowsRuntime]
$decoderType = [Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
$bitmapType = [Windows.Graphics.Imaging.SoftwareBitmap,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
$ocrType = [Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime]
$resultType = [Windows.Media.Ocr.OcrResult,Windows.Foundation,ContentType=WindowsRuntime]
$bridge = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and
    $_.GetParameters().Count -eq 1 -and $_.GetGenericArguments().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation' + [char]96 + '1'
} | Select-Object -First 1

function Wait-Operation($operation, $type) {
    $task = $bridge.MakeGenericMethod($type).Invoke($null, @($operation))
    return $task.GetAwaiter().GetResult()
}

$stream = $streamType::new()
$writer = [System.IO.WindowsRuntimeStreamExtensions]::AsStreamForWrite($stream)
try {
    [Console]::OpenStandardInput().CopyTo($writer)
    $writer.Flush()
    $stream.Seek(0)
    $engine = $ocrType::TryCreateFromUserProfileLanguages()
    if (!$engine) { throw 'No OCR language installed' }
    $decoder = Wait-Operation ($decoderType::CreateAsync($stream)) $decoderType
    $bitmap = Wait-Operation ($decoder.GetSoftwareBitmapAsync()) $bitmapType
    $result = Wait-Operation ($engine.RecognizeAsync($bitmap)) $resultType
    [Console]::WriteLine("line_num" + [char]9 + "left" + [char]9 + "top" + [char]9 + "width" + [char]9 + "height" + [char]9 + "text")
    $i = 0
    foreach ($line in $result.Lines) {
        $i++
        foreach ($word in $line.Words) {
            $box = $word.BoundingRect
            $values = @($i, [int]$box.X, [int]$box.Y, [int]$box.Width, [int]$box.Height, ($word.Text -replace '\s',' '))
            [Console]::WriteLine(($values -join [char]9))
        }
    }
} finally {
    if ($bitmap) { $bitmap.Dispose() }
    $writer.Dispose()
    $stream.Dispose()
}
