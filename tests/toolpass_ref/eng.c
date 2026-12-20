#include <math.h>
#include <string.h>
static float BOT=-10.f; void setbot(double b){BOT=(float)b;}
/* z-map cut: h=height of material per cell (BOT or below = none). out b0,b1 [N*180]: engaged band (tip-relative) per 2deg world-angle bin */
void cut(float*h,int nx,int ny,double x0,double y0,double dx,const double*P,int N,double R,float*b0,float*b1,double*vol){ double rs=R+.6*dx;
 int m=(int)(R/dx)+2; double R2=R*R;
 for(int i=0;i<N;i++){ double x=P[3*i],y=P[3*i+1]; float z=P[3*i+2]; float zb=z>BOT?z:BOT;
  for(int a=0;a<180;a++){ double t=(a+.5)*M_PI/90; int ix=(int)floor((x+rs*cos(t)-x0)/dx),iy=(int)floor((y+rs*sin(t)-y0)/dx);
   float hh=h[iy*nx+ix]; if(hh>zb+1e-4f){b0[i*180+a]=zb-z;b1[i*180+a]=hh-z;} else {b0[i*180+a]=b1[i*180+a]=0;} }
  double v=0; int cx=(int)((x-x0)/dx),cy=(int)((y-y0)/dx);
  for(int j=cy-m;j<=cy+m;j++){ double yy=y0+(j+.5)*dx-y; double q=R2-yy*yy; if(q<=0)continue; double w=sqrt(q);
   int a=(int)ceil((x-w-x0)/dx-.5),b=(int)floor((x+w-x0)/dx-.5); float*r=h+(long)j*nx; for(int k=a;k<=b;k++) if(r[k]>zb){v+=r[k]-zb;r[k]=zb<=BOT?-99.f:zb;} }
  vol[i]=v*dx*dx; } }
/* mechanistic force. T: unit feed dir (2*N). cz: tip compliance poly c0+c1 z+c2 z2 (mm/N) ; Lc: distance tip->critical section
 out[12]: Fpk,Mpk(Nmm at Lc),Tqmean(Nmm),Tqpk,hmax,arc(deg),defl pk(mm), Fx,Fy,zc at Mpk , Fmean-resultant, contact(tooth-deg-weighted) */
void force(int N,const float*b0,const float*b1,const double*T,const double*fz,double R,int Z,double helix,double kc,double mc,double krc,double Lc,const double*cz,const double*ks,double kt,double*out){
 int NR=24; double tb=tan(helix); static double ct[180],st[180]; for(int a=0;a<180;a++){double t=(a+.5)*M_PI/90;ct[a]=cos(t);st[a]=sin(t);}
 for(int i=0;i<N;i++){ double*o=out+12*i; memset(o,0,96); double bm=0,hm=0; double bz=99; int na=0; double H[180];
  for(int a=0;a<180;a++){ H[a]=0; double b=b1[i*180+a]; if(b>0){ double c=ct[a]*T[2*i]+st[a]*T[2*i+1]; if(c>0.07){ H[a]=fz[i]*c; na++; if(b>bm)bm=b; if(b0[i*180+a]<bz)bz=b0[i*180+a]; if(H[a]>hm)hm=H[a]; } } }
  o[4]=hm;o[5]=na*2; if(bm<=0)continue; int ns=(int)ceil((bm-bz)/0.4); if(ns<4)ns=4; double dz=(bm-bz)/ns; double sT=0;
  double F90[180]; for(int a=0;a<180;a++) F90[a]=H[a]>0?kc*pow(H[a]<.002?.002:H[a],1-mc)*dz:0;
  for(int r=0;r<NR;r++){ double Bx=0,By=0,Fx=0,Fy=0,Mx=0,My=0,Tq=0,Dx=0,Dy=0;
   for(int s=0;s<ns;s++){ double zt=bz+(s+.5)*dz; double lag=zt*tb/R; double cc=cz[0]+cz[1]*zt+cz[2]*zt*zt; double sfx=0,sfy=0;
    for(int t=0;t<Z;t++){ /* clockwise spindle: world angle decreases */
     double an=-(2*M_PI*r/NR/Z)+2*M_PI*t/Z+lag; an-=2*M_PI*floor(an/(2*M_PI)); int a=(int)(an*90/M_PI); if(a>179)a=179;
     if(H[a]>0&&zt<b1[i*180+a]&&zt>=b0[i*180+a]){ double Ft=F90[a],Fr=krc*Ft; /* force on tool: opposite cutting dir (cut dir = clockwise (s,-c)) and inward */
       sfx+=-Ft*st[a]-Fr*ct[a]; sfy+=Ft*ct[a]-Fr*st[a]; Tq+=Ft*R; } }
    Fx+=sfx;Fy+=sfy;Mx+=sfx*(Lc-zt);My+=sfy*(Lc-zt);Dx+=sfx*cc;Dy+=sfy*cc; double kk=ks[0]+ks[1]*zt+ks[2]*zt*zt; Bx+=sfx*kk;By+=sfy*kk; }
   double F=hypot(Fx,Fy),M=hypot(Mx,My),D=hypot(Dx,Dy); if(F>o[0])o[0]=F; if(M>o[1]){o[1]=M;o[7]=Fx;o[8]=Fy;o[9]=F>0?Lc-M/F:0;} if(D>o[6])o[6]=D; if(Tq>o[3])o[3]=Tq; double vm=sqrt(Bx*Bx+By*By+3*kt*kt*Tq*Tq); if(vm>o[11])o[11]=vm; sT+=Tq; o[10]+=F/NR; }
  o[2]=sT/NR; } }

void passes(double*ve,const double*L,int n,double acc){ for(int i=1;i<n;i++){double q=sqrt(ve[i-1]*ve[i-1]+2*acc*L[i-1]); if(q<ve[i])ve[i]=q;} for(int i=n-2;i>=0;i--){double q=sqrt(ve[i+1]*ve[i+1]+2*acc*L[i]); if(q<ve[i])ve[i]=q;} }
