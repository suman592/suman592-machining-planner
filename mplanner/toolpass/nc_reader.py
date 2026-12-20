"""Independent Fanuc/RS-274 reader used to verify generated programs (shares no code with the post)."""
import re, math, numpy as np
OKG={0,1,2,3,17,21,28,40,43,49,54,64,80,90,91,94}; OKM={3,5,6,8,9,30,0}
def run(txt,ds=.05):
    """independent RS-274/Fanuc reader: returns points x,y,z,feed(mm/min),rapid,line and a list of faults"""
    bad=[];pts=[];g=0;ab=True;X=Y=Z=None;F=0;S=0;sp=False;tl=False;cool=False;ended=False;pct=0
    L=txt.split('\n')
    if L[0]!='%': bad.append('no leading %')
    mm=[0.]
    for ln,raw in enumerate(L):
        if raw.strip()=='': continue
        if raw.strip()=='%': pct+=1; continue
        if re.search(r'[^A-Z0-9 .\-+%()=]',raw): bad.append((ln,'character',raw))
        if len(raw)>80: bad.append((ln,'long block'))
        if raw.count('(')!=raw.count(')'): bad.append((ln,'comment'))
        t=re.sub(r'\([^)]*\)','',raw).strip()
        if not t: continue
        w=re.findall(r'([A-Z])([-+]?\d*\.?\d*)',t)
        if ''.join(a+b for a,b in w)!=t.replace(' ',''): bad.append((ln,'parse',raw))
        d={}; Gs=[];Ms=[]
        for a,b in w:
            if a=='G':Gs.append(int(b))
            elif a=='M':Ms.append(int(b))
            else:
                if a in d: bad.append((ln,'dup word',raw))
                if a in 'XYZIJF' and '.' not in b: bad.append((ln,'missing decimal',raw))
                d[a]=float(b)
        for q in Gs:
            if q not in OKG: bad.append((ln,'G code',q))
            if q in(0,1,2,3): g=q
            if q==90: ab=True
            if q==91: ab=False
        for q in Ms:
            if q not in OKM: bad.append((ln,'M code',q))
            if q==3: sp=True
            if q==5: sp=False
            if q==30: ended=True
        if 43 in Gs: tl=True
        if 'S' in d:S=d['S']
        if 'F' in d:F=d['F']
        if 28 in Gs: continue
        if not any(a in d for a in 'XYZ'): continue
        n=[d.get('X',X),d.get('Y',Y),d.get('Z',Z)]
        if Z is None and 'Z' not in d: X,Y=n[0],n[1]; continue
        if Z is None: X,Y,Z=n; pts.append((X,Y,Z,0,1,ln)); continue
        o=np.array([X,Y,Z]);e=np.array(n,float)
        if g and (not sp or not tl or F<=0): bad.append((ln,'cut without spindle/H/F'))
        if g in(0,1):
            m=max(1,int(math.ceil(np.linalg.norm(e-o)/ds))); Q=[o+(e-o)*(i+1)/m for i in range(m)]
            if g==0 and np.hypot(*(e-o)[:2])>1e-6 and min(o[2],e[2])<2: bad.append((ln,'XY rapid below Z2'))
        else:
            if 'I' not in d or 'J' not in d: bad.append((ln,'arc centre'))
            c=o[:2]+[d['I'],d['J']]; r0=np.hypot(*(o[:2]-c)); r1=np.hypot(*(e[:2]-c)); mm.append(abs(r0-r1))
            a0=math.atan2(o[1]-c[1],o[0]-c[0]);a1=math.atan2(e[1]-c[1],e[0]-c[0]); sw=(a1-a0)%(2*math.pi) if g==3 else -((a0-a1)%(2*math.pi))
            if abs(sw)>math.pi*1.01: bad.append((ln,'arc over 180',raw))
            m=max(2,int(math.ceil(abs(sw)*r0/ds))); Q=[np.array([c[0]+(r0+(r1-r0)*u)*math.cos(a0+sw*u),c[1]+(r0+(r1-r0)*u)*math.sin(a0+sw*u),o[2]+(e[2]-o[2])*u]) for u in (np.arange(m)+1)/m]
        pts+= [(q[0],q[1],q[2],F if g else 24000,g==0,ln) for q in Q]; X,Y,Z=e
    if pct!=2 or not ended: bad.append('program end')
    return np.array(pts,float),bad,max(mm)
