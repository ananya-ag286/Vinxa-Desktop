$env:PYTHONIOENCODING='utf-8'
$py='bench\asr\.venv\Scripts\python.exe'
$runs=@(
 @('s7_base_interim','6','--model','base','--threads','4','--interim','1'),
 @('s8_tiny_interim','6','--model','tiny','--threads','4','--interim','1'),
 @('s9_base_t6','6','--model','base','--threads','6'),
 @('s10_base_inst2t3','6','--model','base','--threads','3','--instances','2'),
 @('s11_small_t6_nospk','6','--model','small','--threads','6','--speakers','0'),
 @('s12_base_auto','6','--model','base','--threads','4','--lang','auto'),
 @('s13_base_t4_nospk','6','--model','base','--threads','4','--speakers','0'),
 @('s14_base_long20','20','--model','base','--threads','4','--remote','long')
)
foreach($r in $runs){ $tag=$r[0]; $min=$r[1]; $a=$r[2..($r.Count-1)]; if(-not ($a -contains '--speakers')){ $a += @('--speakers','1') }; if(-not ($a -contains '--interim')){ $a += @('--interim','0') }
 "[$(Get-Date -Format HH:mm:ss)] START $tag" | Out-File bench\asr\stream_progress.log -Append -Encoding utf8; & $py bench\asr\bench_stream.py run --minutes $min --tag $tag @a *> "bench\asr\$tag.log"; "[$(Get-Date -Format HH:mm:ss)] END $tag exit $LASTEXITCODE" | Out-File bench\asr\stream_progress.log -Append -Encoding utf8 }
