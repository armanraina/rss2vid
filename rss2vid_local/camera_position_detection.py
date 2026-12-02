"""Anonymous screen geometry only; no face/photo identity representations."""
from collections import Counter
from functools import lru_cache
from math import hypot
from pathlib import Path


@lru_cache(maxsize=3)
def _cascade(name="haarcascade_frontalface_default.xml"):
    import cv2
    classifier=cv2.CascadeClassifier(str(Path(cv2.data.haarcascades)/name))
    if classifier.empty():
        raise ValueError("The packaged local position detector is missing; reinstall Studio's dependencies.")
    return classifier


def detect(rgb):
    import cv2
    cv2.setNumThreads(1)
    if rgb.ndim!=3 or rgb.shape[2]!=3 or not rgb.shape[0] or not rgb.shape[1]:
        raise ValueError("Position detection needs a readable RGB camera frame.")
    height,width=rgb.shape[:2]
    scale=min(1,960/width)
    image=cv2.resize(rgb,(round(width*scale),round(height*scale))) if scale<1 else rgb
    gray=cv2.equalizeHist(cv2.cvtColor(image,cv2.COLOR_RGB2GRAY))
    boxes=[]
    for model,flipped in (("haarcascade_frontalface_default.xml",False),
                           ("haarcascade_frontalface_alt2.xml",False),
                           ("haarcascade_profileface.xml",False),("haarcascade_profileface.xml",True)):
        found=_cascade(model).detectMultiScale(cv2.flip(gray,1) if flipped else gray,
                                               scaleFactor=1.1,minNeighbors=4,minSize=(24,24))
        for x,y,bw,bh in found:
            if flipped:
                x=gray.shape[1]-x-bw
            if any(max(0,min(x+bw,a+c)-max(x,a))*max(0,min(y+bh,b+d)-max(y,b))>
                   .45*min(bw*bh,c*d) for a,b,c,d in boxes):
                continue
            boxes.append((x,y,bw,bh))
    h,w=gray.shape
    return [[float(x/w),float(y/h),float(bw/w),float(bh/h)]
            for x,y,bw,bh in sorted(boxes,key=lambda box:int(box[0]))[:8]]


def associate(previous, rectangles):
    """Associate nearby anonymous positions; callers must retain lost-track uncertainty."""
    proposed={}
    for track in previous:
        x,y,w,h=track["rect"]
        distances=[]
        for index,(a,b,c,d) in enumerate(rectangles):
            ratio=(c*d)/(w*h) if w*h else 0
            distance=hypot(a+c/2-x-w/2,b+d/2-y-h/2)
            if .5<=ratio<=2 and distance<=.12:
                distances.append((distance,index))
        distances.sort()
        if distances and (len(distances)==1 or distances[1][0]-distances[0][0]>=.08):
            proposed[track["id"]]=distances[0][1]
    counts=Counter(proposed.values())
    return {key:value for key,value in proposed.items() if counts[value]==1}


def mouth_motion(previous,current,rectangle):
    import cv2
    import numpy as np
    x,y,w,h=rectangle
    height,width=current.shape
    a,b,c,d=round(x*width),round(y*height),round((x+w)*width),round((y+h)*height)
    if c-a<8 or d-b<8:
        return 0.
    before=previous[b:d,a:c]
    after=current[b:d,a:c]
    if before.shape!=after.shape or not before.size:
        raise ValueError("Camera motion samples must use aligned frames.")
    delta=np.abs(cv2.resize(after,(32,32)).astype(float)-cv2.resize(before,(32,32)).astype(float))
    return float(max(0,delta[19:30,5:27].mean()-1.1*delta[4:14,5:27].mean()))


def follow(previous,current,rectangle):
    import cv2
    import numpy as np
    height,width=previous.shape
    x,y,w,h=rectangle
    mask=np.zeros_like(previous)
    mask[round(y*height):round((y+h)*height),round(x*width):round((x+w)*width)]=255
    points=cv2.goodFeaturesToTrack(previous,maxCorners=30,qualityLevel=.05,minDistance=3,mask=mask)
    if points is None or len(points)<5:
        return None
    moved,status,_=cv2.calcOpticalFlowPyrLK(previous,current,points,None,winSize=(15,15),maxLevel=2)
    if moved is None:
        return None
    returned,back,_=cv2.calcOpticalFlowPyrLK(current,previous,moved,None,winSize=(15,15),maxLevel=2)
    if returned is None:
        return None
    good=(status.ravel()!=0)&(back.ravel()!=0)&(np.linalg.norm(returned-points,axis=2).ravel()<1.5)
    if good.sum()<5:
        return None
    dx,dy=np.median((moved-points)[good],axis=0).ravel()/[width,height]
    if abs(dx)>.08 or abs(dy)>.08 or not 0<=x+dx<=1-w or not 0<=y+dy<=1-h:
        return None
    return [float(x+dx),float(y+dy),w,h]
