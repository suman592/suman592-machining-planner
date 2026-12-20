"""Finite-element end mill: twisted fluted bar, hex8 with incompatible modes, clamped at the holder face."""
import numpy as np, math
from scipy.linalg import solve_triangular
E,NU=580000.,.22
class Tool:
    def __init__(s,R,Z,hel,core,zf,runout,dn,zneck,dsh,L,nr=6,nt=60,dz=.5):
        s.R,s.Z,s.L=R,Z,L; nz=int(round(L/dz)); s.nr,s.nt,s.nz=nr,nt,nz; th=np.arange(nt)*2*np.pi/nt
        z=np.linspace(0,L,nz+1); u=(th*Z/2/np.pi)%1
        def prof(u):  # land, rake drop, gullet, back
            x=[0,.04,.14,.22,.40,.62,.82,1]; y=[1,.97,core+.10,core,core+.02,.80,.95,1]; from scipy.interpolate import PchipInterpolator as Q; return Q(x,y)(u)
        pr=prof(u)*R if core<1 else np.full(nt,R); tw=0; X=np.zeros((nz+1,nt*nr+1,3)); s.rad=np.zeros((nz+1,nt)); s.tw=np.zeros(nz+1)
        for k,zz in enumerate(z):
            w=0 if zz<=zf else min(1,(zz-zf)/runout); w=w*w*(3-2*w); rd=(dn if zz<=zneck else dsh)/2
            r=pr*(1-w)+rd*w; tk=math.tan(math.radians(hel))/R*min(zz,zf+runout) if core<1 else 0
            s.rad[k]=r; s.tw[k]=tk; X[k,0]=[0,0,zz]
            for i in range(nr): q=((i+1)/nr)**.8; X[k,1+i*nt:1+(i+1)*nt]=np.c_[q*r*np.cos(th+tk),q*r*np.sin(th+tk),np.full(nt,zz)]
        s.X=X; s.z=z; m=nt*nr+1; s.m=m
        q=[]
        for j in range(nt):
            j2=(j+1)%nt; q.append([0,1+j,1+j2,0])
            for i in range(nr-1): q.append([1+i*nt+j,1+(i+1)*nt+j,1+(i+1)*nt+j2,1+i*nt+j2])
        s.q=np.array(q); s.build()
    def shape(s):
        g=1/math.sqrt(3); S=np.array([[-1,-1,-1],[1,-1,-1],[1,1,-1],[-1,1,-1],[-1,-1,1],[1,-1,1],[1,1,1],[-1,1,1]],float); return S,S*g
    def build(s):
        S,G=s.shape(); lam=E*NU/(1+NU)/(1-2*NU); mu=E/2/(1+NU); D=np.zeros((6,6)); D[:3,:3]=lam; D[range(3),range(3)]+=2*mu; D[range(3,6),range(3,6)]=mu; s.D=D
        s.A=[];s.Bk=[]; ndof=3*s.m; A=np.zeros((ndof,ndof)); s.L_=[];s.O_=[]
        s.Be=[];s.Ge=[]
        for k in range(s.nz):
            xe=np.concatenate([s.X[k][s.q],s.X[k+1][s.q]],1); ne=len(xe)
            def dN(g): return np.array([[S[a,0]*(1+S[a,1]*g[1])*(1+S[a,2]*g[2]),S[a,1]*(1+S[a,0]*g[0])*(1+S[a,2]*g[2]),S[a,2]*(1+S[a,0]*g[0])*(1+S[a,1]*g[1])] for a in range(8)])/8
            J0=np.einsum('ai,eaj->eij',dN([0,0,0]),xe); d0=np.linalg.det(J0); J0i=np.linalg.inv(J0)
            Kuu=np.zeros((ne,24,24));Kua=np.zeros((ne,24,9));Kaa=np.zeros((ne,9,9)); Bs=[]
            for g in G:
                J=np.einsum('ai,eaj->eij',dN(g),xe); dj=np.linalg.det(J); Ji=np.linalg.inv(J); dx=np.einsum('eij,aj->eai',Ji,dN(g))
                B=np.zeros((ne,6,24)); 
                def put(B,dx,n):
                    for a in range(n):
                        x,y,zz=dx[:,a,0],dx[:,a,1],dx[:,a,2]; B[:,0,3*a]=x;B[:,1,3*a+1]=y;B[:,2,3*a+2]=zz;B[:,3,3*a]=y;B[:,3,3*a+1]=x;B[:,4,3*a+1]=zz;B[:,4,3*a+2]=y;B[:,5,3*a]=zz;B[:,5,3*a+2]=x
                put(B,dx,8); dm=np.diag(-2*g); di=np.einsum('eij,aj->eai',J0i,dm)*(d0/dj)[:,None,None]; Bi=np.zeros((ne,6,9)); put(Bi,di,3)
                DB=np.einsum('ij,ejk->eik',D,B); DI=np.einsum('ij,ejk->eik',D,Bi)
                Kuu+=np.einsum('eji,ejk,e->eik',B,DB,dj);Kua+=np.einsum('eji,ejk,e->eik',B,DI,dj);Kaa+=np.einsum('eji,ejk,e->eik',Bi,DI,dj); Bs.append((B,Bi))
            X_=np.linalg.solve(Kaa,np.transpose(Kua,(0,2,1))); Ke=Kuu-np.einsum('eij,ejk->eik',Kua,X_); s.Ge.append((Bs,X_))
            lo=(3*s.q[:,:,None]+np.arange(3)).reshape(ne,12)
            for e in range(1):pass
            I=np.repeat(lo[:,:,None],12,2);Jj=np.repeat(lo[:,None,:],12,1)
            np.add.at(A,(I,Jj),Ke[:,:12,:12]);An=np.zeros((ndof,ndof));np.add.at(An,(I,Jj),Ke[:,12:,12:]); o=np.zeros((ndof,ndof)); np.add.at(o,(I,Jj),Ke[:,12:,:12])
            Lk=np.linalg.cholesky(A); M=solve_triangular(Lk,o.T,lower=True,check_finite=False).T; s.L_.append(Lk); s.O_.append(M); A=An-M@M.T
    def solve(s,F):
        F=F.reshape(s.nz+1,-1); y=[]
        for k in range(s.nz): r=F[k].copy(); r-= s.O_[k-1]@y[-1] if k else 0; y.append(solve_triangular(s.L_[k],r,lower=True,check_finite=False))
        u=np.zeros((s.nz+1,3*s.m)); 
        for k in range(s.nz-1,-1,-1): r=y[k]-(s.O_[k].T@u[k+1] if k<s.nz-1 else 0); u[k]=solve_triangular(s.L_[k].T,r,lower=False,check_finite=False)
        return u.reshape(s.nz+1,s.m,3)
    def layer(s,k):  # nodal area weights
        w=np.zeros(s.m); x=s.X[k][s.q]; a=.5*abs((x[:,2,0]-x[:,0,0])*(x[:,3,1]-x[:,1,1])-(x[:,3,0]-x[:,1,0])*(x[:,2,1]-x[:,0,1])); np.add.at(w,s.q,np.repeat(a[:,None]/4,4,1)); return w/w.sum()
    def load(s,z0,z1,Fx=0,Fy=0,Tq=0):
        F=np.zeros((s.nz+1,s.m,3)); z=s.z; dz=z[1]; wz=np.array([max(0,min(z1,zz+dz/2)-max(z0,zz-dz/2)) for zz in z]); wz/=wz.sum()
        for k in np.nonzero(wz)[0]:
            w=s.layer(k); F[k,:,0]+=Fx*wz[k]*w;F[k,:,1]+=Fy*wz[k]*w
            if Tq: x=s.X[k]; r2=(w*(x[:,0]**2+x[:,1]**2)).sum(); F[k,:,0]-=Tq*wz[k]*w*x[:,1]/r2;F[k,:,1]+=Tq*wz[k]*w*x[:,0]/r2
        return F
    def vm(s,u):
        """surface von Mises: gauss values extrapolated to nodes, averaged; returns [nz+1,m]"""
        S,G=s.shape(); acc=np.zeros((s.nz+1,s.m,6)); cnt=np.zeros((s.nz+1,s.m)); r3=math.sqrt(3); Xt=np.array([[np.prod([(1+S[a,d]*S[g,d]*r3)/2 for d in range(3)]) for g in range(8)] for a in range(8)])
        for k in range(s.nz):
            Bs,X_=s.Ge[k]; ue=np.concatenate([u[k][s.q],u[k+1][s.q]],1).reshape(len(s.q),24); al=-np.einsum('eij,ej->ei',X_,ue)
            sg=np.stack([np.einsum('ij,ej->ei',s.D,np.einsum('eij,ej->ei',B,ue)+np.einsum('eij,ej->ei',Bi,al)) for B,Bi in Bs],1); sn=np.einsum('ag,egi->eai',Xt,sg)
            for a in range(4): np.add.at(acc[k],s.q[:,a],sn[:,a]);np.add.at(cnt[k],s.q[:,a],1);np.add.at(acc[k+1],s.q[:,a],sn[:,a+4]);np.add.at(cnt[k+1],s.q[:,a],1)
        t=acc/cnt[...,None]; return np.sqrt(.5*((t[...,0]-t[...,1])**2+(t[...,1]-t[...,2])**2+(t[...,2]-t[...,0])**2)+3*(t[...,3]**2+t[...,4]**2+t[...,5]**2))
