"""Statistical diagnostics for stochastic PCG outputs."""
from __future__ import annotations
import math
from collections import Counter
from typing import Iterable, Sequence
import numpy as np

def _points(points):
    p=np.asarray(points,dtype=float)
    if p.size==0:return np.empty((0,2),dtype=float)
    if p.ndim!=2 or p.shape[1]!=2: raise ValueError('points must have shape (N, 2)')
    return p

def nearest_neighbor_distances(points):
    p=_points(points)
    if len(p)<2:return np.empty(0,dtype=float)
    d=p[:,None,:]-p[None,:,:]
    d2=np.einsum('ijk,ijk->ij',d,d); np.fill_diagonal(d2,np.inf)
    return np.sqrt(np.min(d2,axis=1))

def clark_evans_index(points,bounds:Sequence[float]|None=None):
    p=_points(points)
    if len(p)<2:return float('nan')
    if bounds is None:x0,x1=float(np.min(p[:,0])),float(np.max(p[:,0])); y0,y1=float(np.min(p[:,1])),float(np.max(p[:,1]))
    else:
        if len(bounds)!=4:raise ValueError('bounds must be (xmin, xmax, ymin, ymax)')
        x0,x1,y0,y1=map(float,bounds)
    area=(x1-x0)*(y1-y0)
    if area<=0:return float('nan')
    return float(np.mean(nearest_neighbor_distances(p))/(.5/math.sqrt(len(p)/area)))

def lag_autocorrelation(values,lag=1):
    x=np.asarray(list(values))
    if lag<1 or len(x)<=lag:return float('nan')
    if not np.issubdtype(x.dtype,np.number):
        labels={v:i for i,v in enumerate(dict.fromkeys(x.tolist()))}; x=np.asarray([labels[v] for v in x.tolist()],dtype=float)
    else:x=x.astype(float)
    a,b=x[:-lag],x[lag:]
    if np.std(a)==0 or np.std(b)==0:return 1.0 if np.array_equal(a,b) else 0.0
    return float(np.corrcoef(a,b)[0,1])

def shannon_entropy(values,*,base=2.0):
    x=list(values)
    if not x:return 0.0
    c=np.asarray(list(Counter(x).values()),dtype=float); p=c/c.sum()
    return float(-(p*np.log(p)).sum()/np.log(base))

def normalized_entropy(values):
    x=list(values)
    if not x:return 0.0
    k=len(set(x)); return shannon_entropy(x)/(math.log2(k) if k>1 else 1.0)

def periodicity_score(values,*,max_lag=None):
    x=list(values); n=len(x)
    if n<4:return 0.0
    max_lag=max_lag or max(2,min(n//3,12))
    corr=[abs(lag_autocorrelation(x,l)) for l in range(2,max_lag+1)]
    # A periodic sequence can have maximal entropy over its alphabet, so
    # entropy must not suppress the lag-correlation signal.  Entropy remains
    # available as a separate diagnostic for long-tail material rotation.
    return float(max(corr,default=0.0))

def anti_periodicity(values,*,max_lag=None,threshold=.65):return periodicity_score(values,max_lag=max_lag)<threshold

def distribution_summary(values):
    x=np.asarray(list(values),dtype=float)
    if x.size==0:return {'count':0,'mean':None,'std':None,'min':None,'max':None,'cv':None}
    mean=float(np.mean(x)); std=float(np.std(x))
    return {'count':int(x.size),'mean':mean,'std':std,'min':float(np.min(x)),'max':float(np.max(x)),'cv':float(std/abs(mean)) if mean else None}

def spatial_statistics(points,*,bounds=None):
    p=_points(points); nn=nearest_neighbor_distances(p)
    return {'count':int(len(p)),'clark_evans_R':clark_evans_index(p,bounds),'nearest_neighbor_mean':float(np.mean(nn)) if len(nn) else None}

__all__=['nearest_neighbor_distances','clark_evans_index','lag_autocorrelation','shannon_entropy','normalized_entropy','periodicity_score','anti_periodicity','distribution_summary','spatial_statistics']
