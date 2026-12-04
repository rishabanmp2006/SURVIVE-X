"""Compile the actual pollTouch function against a deterministic ADC and display."""
import argparse
import json
import math
import statistics
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SKETCH = 'unoq_sketch/unoq_sketch.ino'
STUB = r"""
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <iostream>
#include <string>
using namespace std;
#define TOUCH_USE_SOFT_SPI 1
#define TOUCH_CS_PIN 6
#define LOW 0
#define HIGH 1
#define constrain(v,l,h) min<long>(h,max<long>(l,v))
struct String: string {
 using string::string;
 String(int n):string(to_string(n)) {}
 String(const string &v):string(v) {}
};
uint32_t t=0, onset=0, touchMaxGapUs=0, eventSeq=0, acknowledgedFrameId=1;
uint32_t touchTotalSamples=0,touchDownCount=0,touchUpCount=0,touchShortTapCount=0;
uint32_t touchDrawUs=0,touchStartUs=0,touchReleaseUs=0,touchDownSeq=0,touchUpSeq=0;
bool pressed=false,touchDown=false,guiActive=true,hasTouchCal=true,touchEnabled=true;
int touchProbe=0,touchSnapshot=0,touchZMin=4095,touchZMax=0,touchLastRaw[3];
const char *activeSession="test";
float calA0=.1,calA1=0,calA2=0,calB0=0,calB1=.1,calB2=0;
uint32_t micros(){return t;} uint32_t millis(){return t/1000;}
void digitalWrite(int,int) {}
int atomic_get(int *p){return *p;} void atomic_set(int *p,int v){*p=v;} void atomic_dec(int *p){--*p;}
int reads=0, lat=-1, err=-1, downerr=-1, downs=0, ups=0;
int touchAxis(int command){
 if(!pressed) return 0;
 if((command & 0xf0)==0xb0) return 120;
 bool spike=(reads++%6)==0;
 return (command & 0xf0)==0xd0 ? (spike?2200:1600):1200;
}
struct {void drawCircle(int x,int y,int,int){lat=t-onset;err=lround(hypot(x-160,y-120));}} tft;
struct {void notify(const char*,const char*,String,uint32_t,String data,uint32_t){
 if(data.find("down,")==0) {downs++; downerr=abs(stoi(data.substr(5))-1600)/10;} if(data.find("up,")==0) ups++;
}} Bridge;
"""
MAIN = r"""
int main(){
 for(int trial=0;trial<200;trial++){
  onset=300000+trial*350137; int width=8000+(trial%25)*1000;
  downs=ups=reads=0;lat=err=downerr=-1;
  for(;t<onset+width+30000;t+=100){
   pressed=t>=onset && t<onset+width; pollTouch();
  }
  cout<<downs<<" "<<ups<<" "<<lat<<" "<<err<<" "<<downerr<<"\n";
 }
}
"""


def replay(source):
    a = source.index('int stableAxis(') if 'int stableAxis(' in source else source.index('void pollTouch() {')
    b = source.index('// -------',source.index('void pollTouch() {',a))
    with tempfile.TemporaryDirectory() as temp:
        exe = Path(temp)/'touch'
        subprocess.run(['c++','-std=c++17','-x','c++','-','-o',exe],input=STUB+source[a:b]+MAIN,
                       text=True,check=True)
        rows = [list(map(int,l.split())) for l in subprocess.check_output([exe],text=True).splitlines()]
    lat=sorted(r[2]/1000 for r in rows if r[2]>=0)
    return dict(trials=len(rows),single=sum(r[:2]==[1,1] for r in rows),
                duplicate=sum(r[0]>1 or r[1]>1 for r in rows),rings=len(lat),
                feedback_p95_ms=lat[math.ceil(.95*len(lat))-1],
                down_error_p95_px=sorted(r[4] for r in rows if r[4]>=0)[math.ceil(.95*sum(r[4]>=0 for r in rows))-1],
                median_ring_error_px=statistics.median(r[3] for r in rows if r[3]>=0))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline',default='1b2f1c0')
    args=parser.parse_args()
    old=subprocess.check_output(['git','show',args.baseline+':'+SKETCH],cwd=ROOT,text=True)
    print(json.dumps(dict(baseline=replay(old),candidate=replay((ROOT/SKETCH).read_text())),indent=2))
