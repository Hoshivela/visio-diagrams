param([string]$Folder)
$ErrorActionPreference='Stop'
$stream=[IO.File]::OpenRead((Join-Path $Folder 'Setup.exe'))
$pe=[Reflection.PortableExecutable.PEReader]::new($stream)
try {
 $metadata=[Reflection.Metadata.PEReaderExtensions]::GetMetadataReader($pe)
 $block=$pe.GetSectionData($pe.PEHeaders.CorHeader.ResourcesDirectory.RelativeVirtualAddress)
 foreach ($handle in $metadata.ManifestResources) {
    $resource=$metadata.GetManifestResource($handle)
    $name=$metadata.GetString($resource.Name)
    if ($name -cnotin 'frozen','tools' -or !$resource.Implementation.IsNil) {throw 'Unexpected resource'}
    $length=[BitConverter]::ToInt32([byte[]]$block.GetContent($resource.Offset,4),0)
    [IO.File]::WriteAllBytes((Join-Path $Folder $name),[byte[]]$block.GetContent(($resource.Offset+4),$length))
 }
} finally {$pe.Dispose();$stream.Dispose()}
