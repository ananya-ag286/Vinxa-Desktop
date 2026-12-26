$env:PYTHONIOENCODING='utf-8'
$py='bench\asr\.venv\Scripts\python.exe'
$runs=@(
 @('s1_base_t4','--model','base','--threads','4'),
 @('s2_small_t4','--model','small','--threads','4'),
 @('s3_tiny_t4','--model','tiny','--threads','4'),
 @('s4_small_t6','--model','small','--threads','6'),
 @('s5_small_w2t3','--model','small','--threads','3','--workers','2'),
 @('s6_small_inst2t3','--model','small','--threads','3','--instances','2')
)
foreach($r in $runs){ $tag=$r[0]; $a=$r[1..($r.Count-1)]; "[$(Get-Date -Format HH:mm:ss)] START $tag" | Out-File bench\asr\stream_progress.log -Append -Encoding utf8; & $py bench\asr\bench_stream.py run --minutes 6 --speakers 1 --interim 0 --tag $tag @a *> "bench\asr\$tag.log"; "[$(Get-Date -Format HH:mm:ss)] END $tag exit $LASTEXITCODE" | Out-File bench\asr\stream_progress.log -Append -Encoding utf8 }
