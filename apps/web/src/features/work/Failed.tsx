export function Failed(props:{reason:string;retry:()=>void}) {
  return <div class="centered" role="alert"><p>{props.reason}</p><button class="outline" onClick={()=>props.retry()}>再試行</button></div>;
}