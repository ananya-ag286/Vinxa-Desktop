$env:PYTHONIOENCODING='utf-8'
$py='bench\asr\.venv\Scripts\python.exe'
function Step($tag,$script,$argv){ "[$(Get-Date -Format HH:mm:ss)] START $tag" | Out-File bench\asr\stream_progress.log -Append -Encoding utf8; & $py $script @argv *> "bench\asr\$tag.log"; "[$(Get-Date -Format HH:mm:ss)] END $tag exit $LASTEXITCODE" | Out-File bench\asr\stream_progress.log -Append -Encoding utf8 }
Step 's14_base_long20' 'bench\asr\bench_stream.py' @('run','--minutes','20','--model','base','--threads','4','--remote','long','--speakers','1','--interim','0','--tag','s14_base_long20')
Step 'attrib_base' 'bench\asr\bench_attrib.py' @('--model','base','--tag','attrib_base')
Step 'acc_small_b5_prompt' 'bench\asr\bench_batch.py' @('accuracy','--models','small','--beam','5','--prompt','--sets','hi_clean','hi_short','hi_mixed','--tag','acc_small_b5_prompt')
Step 'acc_small_b5_fb' 'bench\asr\bench_batch.py' @('accuracy','--models','small','--beam','5','--prompt','--fallback','--sets','hi_clean','hi_mixed','--tag','acc_small_b5_fb')
