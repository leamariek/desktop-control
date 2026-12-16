$ErrorActionPreference='Stop'
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
$A=[System.Windows.Automation.AutomationElement]
$T=[System.Windows.Automation.TreeScope]
$V=[System.Windows.Automation.ValuePattern]
$R=[System.Windows.Automation.RangeValuePattern]
$I=[System.Windows.Automation.InvokePattern]
$S=[System.Windows.Automation.ScrollPattern]
$all=[System.Windows.Automation.Condition]::TrueCondition
function Key($obj) {return ($obj.GetRuntimeId() -join '-')}
function Eligible($obj) {return ($obj.Current.IsEnabled -and !$obj.Current.IsOffscreen -and !$obj.Current.IsPassword)}
function Has-Modal($top, $processId) {
 $modal=[System.Windows.Automation.PropertyCondition]::new([System.Windows.Automation.WindowPattern]::IsModalProperty,$true)
 $visible=[System.Windows.Automation.PropertyCondition]::new($A::IsOffscreenProperty,$false)
 $owner=[System.Windows.Automation.PropertyCondition]::new($A::ProcessIdProperty,[int]$processId)
 $filter=[System.Windows.Automation.AndCondition]::new($owner,$modal,$visible)
 return ($null -ne $A::RootElement.FindFirst($T::Children,$filter) -or $null -ne $top.FindFirst($T::Descendants,$filter))
}
function Assert-CurrentTarget {
 if((Has-Modal $top $req.window.pid) -or !(Eligible $top) -or !(Eligible $control) -or
    $top.Current.Name -cne $req.window.title -or $control.Current.Name -cne $req.item.name -or
    (Key $control) -cne $req.item.id -or [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds() -ge ($req.expires*1000)){throw 'Changed'}
}
function Invoke-DesktopRequest($req) {
if($req.op -notin @('windows','inspect','apply')){throw 'Invalid operation'}
$wins=@()
$top=$null
foreach ($el in $A::RootElement.FindAll($T::Children,$all)){
 try{
  $c=$el.Current
  if($c.ProcessId -eq $req.self -or ($req.only -and $req.only -ne $c.ProcessId) -or ($req.window -and $c.ProcessId -ne $req.window.pid)){continue}
  if(!$c.Name -or !$c.NativeWindowHandle -or !(Eligible $el) -or $c.ControlType.ProgrammaticName -ne 'ControlType.Window'){continue}
  $proc=Get-Process -Id $c.ProcessId
  if($proc.ProcessName -match 'terminal|console|conhost|cmd$|powershell|pwsh|keepass|1password|bitwarden|credential|vault|logon|consent|mintty|wsl|^code$|putty'){continue}
  $row=@{id=(Key $el);pid=$c.ProcessId;title=$c.Name;start=$proc.StartTime.ToFileTime().ToString();handle=$c.NativeWindowHandle}
  if($req.op -eq 'windows'){$wins+=$row;continue}
  if($req.window.id -ceq $row.id -and $req.window.handle -eq $row.handle -and $req.window.title -ceq $row.title -and $req.window.start -eq $row.start){$top=$el;break}
 }catch{continue}
}
if($req.op -eq 'windows'){return @{windows=$wins}}
if(!$top){return @{error='target'}}
$items=@()
$control=$null
foreach($node in $top.FindAll($T::Descendants,$all)){
 try{
  if(!(Eligible $node) -or $node.Current.ProcessId -ne $req.window.pid){continue}
  $c=$node.Current
  $kind=$null;$pos=$null;$method=''
  $p=$null
  if($c.ControlType.ProgrammaticName -in @('ControlType.Edit','ControlType.Document') -and $node.TryGetCurrentPattern($V::Pattern,[ref]$p) -and !$p.Current.IsReadOnly -and (!$req.expected -or (Key $node) -ceq $req.item.id) -and [string]::Equals($p.Current.Value,[string]$req.expected,[StringComparison]::Ordinal)){
   $kind='type';$b=$c.BoundingRectangle;$pos="$([int]($b.X+$b.Width/2)),$([int]($b.Y+$b.Height/2))"
  }
  elseif($c.ControlType.ProgrammaticName -eq 'ControlType.TabItem'){
   if($node.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern,[ref]$p)){$method='select'}
   elseif($node.TryGetCurrentPattern($I::Pattern,[ref]$p)){$method='invoke'}
   else{continue}
   $kind='tab';$b=$c.BoundingRectangle;$pos="$([int]($b.X+$b.Width/2)),$([int]($b.Y+$b.Height/2))"
  }
  elseif($c.ControlType.ProgrammaticName -eq 'ControlType.CheckBox' -and $node.TryGetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern,[ref]$p)){
   $state=[int]$p.Current.ToggleState
   if($state -notin @(0,1)){continue}
   $kind='toggle';$b=$c.BoundingRectangle;$pos="$([int]($b.X+$b.Width/2)),$([int]($b.Y+$b.Height/2))"
  }
  elseif($c.ControlType.ProgrammaticName -eq 'ControlType.Button' -and $node.TryGetCurrentPattern($I::Pattern,[ref]$p)){
   $kind='click';$b=$c.BoundingRectangle;$pos="$([int]($b.X+$b.Width/2)),$([int]($b.Y+$b.Height/2))"
  }
  elseif($c.ControlType.ProgrammaticName -eq 'ControlType.ScrollBar' -and $node.TryGetCurrentPattern($R::Pattern,[ref]$p) -and !$p.Current.IsReadOnly){$kind='scroll';$pos=$p.Current.Value;$method='range'}
  elseif($node.TryGetCurrentPattern($S::Pattern,[ref]$p) -and $p.Current.VerticallyScrollable){$kind='scroll';$pos=$p.Current.VerticalScrollPercent;$method='view'}
  if(!$kind){continue}
  $row=@{id=(Key $node);kind=$kind;name=$c.Name;position=$pos;method=$method}
  if($kind -eq 'toggle'){$row.checked=($state -eq 1)}
  $items+=$row
  if($req.op -eq 'apply' -and $row.id -ceq $req.item.id -and $kind -ceq $req.item.kind -and $c.Name -ceq $req.item.name -and $method -ceq $req.item.method -and $pos -eq $req.item.position){
    $control=$node;$pattern=$p
  }
 }catch{continue}
}
if($req.op -eq 'inspect'){
 if(Has-Modal $top $req.window.pid){return @{error='target'}}
 return @{items=$items}
}
if(!$control -or !(Eligible $control) -or !(Eligible $top) -or $top.Current.Name -cne $req.window.title -or $control.Current.Name -cne $req.item.name){throw 'Changed'}
if((Get-FileHash -LiteralPath $req.file -Algorithm SHA256).Hash -ne $req.digest -or [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds() -gt ($req.expires*1000)){throw 'Expired'}
$ok=$false
switch ($req.item.kind) {
 'type' {
   if(!$control -or $pattern.Current.IsReadOnly -or ![string]::Equals($pattern.Current.Value,[string]$req.expected,[StringComparison]::Ordinal)){throw 'Changed text'}
   Assert-CurrentTarget; $pattern.SetValue([string]$req.text)
   $ok=[string]::Equals($pattern.Current.Value,[string]$req.text,[StringComparison]::Ordinal)
 }
 'tab' {
   if($req.item.method -eq 'select'){
     if(!$pattern.Current.IsSelected){Assert-CurrentTarget; $pattern.Select()}
     $ok=$pattern.Current.IsSelected
   }else{
     $parent=[System.Windows.Automation.TreeWalker]::ControlViewWalker.GetParent($control)
     if($parent.Current.ControlType.ProgrammaticName -ne 'ControlType.Tab'){throw 'Parent changed'}
     Assert-CurrentTarget; $pattern.Invoke()
     Start-Sleep -Milliseconds 180
     $ok=($parent.Current.Name -ceq $req.item.name)
   }
 }
 'click' {Assert-CurrentTarget; $pattern.Invoke()}
 'toggle' {
   $before=[int]$pattern.Current.ToggleState
   if($before -notin @(0,1) -or $before -ne [int]$req.item.checked){throw 'Setting changed'}
   $desired=[int]($req.direction -eq 1)
   if($desired -ne $before){Assert-CurrentTarget; $pattern.Toggle()}
   $ok=([int]$pattern.Current.ToggleState -eq $desired)
 }
 'scroll' {
   $prev=$req.item.position
   if($req.item.method -eq 'range'){
    $c=$pattern.Current
    if($prev -ne $c.Value){throw 'Moved'}
    $dest=[Math]::Min([double]$c.Maximum,[Math]::Max([double]$c.Minimum,($c.Value+$req.direction*[Math]::Max([double]1,$c.LargeChange))))
    if($dest -eq $prev){throw 'Limit'}
    Assert-CurrentTarget; $pattern.SetValue($dest)
    $ok=(($pattern.Current.Value-$prev)*$req.direction -gt 0)
   }else{
    if($prev -ne $pattern.Current.VerticalScrollPercent){throw 'Moved'}
    $amount=if($req.direction -gt 0){'SmallIncrement'}else{'SmallDecrement'}
    Assert-CurrentTarget; $pattern.Scroll('NoAmount',$amount)
    $ok=(($pattern.Current.VerticalScrollPercent-$prev)*$req.direction -gt 0)
   }
 }
 default {throw 'Unknown'}
}
if($ok){return @{result='verified'}}else{return @{result='requested'}}
}

while ($null -ne ($line = [Console]::ReadLine())) {
 try {
  $reply = Invoke-DesktopRequest (ConvertFrom-Json -InputObject $line)
  [Console]::WriteLine((ConvertTo-Json -InputObject $reply -Compress -Depth 5))
 } catch {
  [Console]::WriteLine('{"error":true}')
 } finally {
  $line=$null
  $reply=$null
  $Error.Clear()
 }
}
