$env:PYTHONIOENCODING='utf-8'
$py='bench\asr\.venv\Scripts\python.exe'
$steps=@(
 @('accuracy','--models','tiny','base','small','--beam','1','--tag','acc_b1'),
 @('accuracy','--models','tiny','base','small','--beam','1','--prompt','--sets','hi_clean','hi_short','hi_noise10','hi_phone','hi_quiet','hi_mixed','--tag','acc_b1_hiprompt'),
 @('langid','--models','tiny','base','small','--tag','langid'),
 @('accuracy','--models','tiny','base','small','--beam','1','--lang','auto','--sets','en_clean','hi_clean','hi_mixed','--tag','acc_b1_auto'),
 @('threads','--models','base','small','--threads','2','4','6','8','12','--tag','threads'),
 @('halluc','--models','tiny','base','small','--tag','halluc'),
 @('accuracy','--models','tiny','base','small','--beam','5','--sets','en_clean','hi_clean','hi_mixed','ami_gnani_excerpt','--tag','acc_b5')
)
foreach($s in $steps){ $tag=$s[-1]; "[$(Get-Date -Format HH:mm:ss)] START $tag" | Out-File bench\asr\batch_progress.log -Append -Encoding utf8; & $py bench\asr\bench_batch.py @s *> "bench\asr\$tag.log"; "[$(Get-Date -Format HH:mm:ss)] END $tag exit $LASTEXITCODE" | Out-File bench\asr\batch_progress.log -Append -Encoding utf8 }
