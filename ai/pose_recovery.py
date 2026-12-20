"""Bounded, current-frame pose reacquisition around recently verified people.

Search anchors contain boxes and timestamps only. Old keypoints never become
observations. A recovered pose needs the same independent detector, body support
and confidence gates as a global pose before it can enter the fall engine.
"""
from dataclasses import dataclass, replace
from collections import deque
import math

from ai.person_verifier import iou, same_body, supported_pose, valid_box, verify_people


def restore_view_points(points, bounds, rotation):
    if rotation not in (0,90,-90):
        raise ValueError('Unsupported recovery view')
    x1, y1, x2, y2 = bounds
    width, height = x2-x1, y2-y1
    view_width, view_height = (height, width) if rotation else (width, height)
    mapped=[]
    for x,y,confidence in points:
        if not (0 <= x < view_width and 0 <= y < view_height):
            confidence=0.
        if rotation==90:
            x,y=y,height-1-x
        elif rotation==-90:
            x,y=width-1-y,x
        elif rotation!=0:
            raise ValueError('Unsupported recovery view')
        mapped.append((x+x1,y+y1,confidence))
    return tuple(mapped)


def restore_view_boxes(boxes, bounds, rotation):
    if rotation not in (0,90,-90):
        raise ValueError('Unsupported recovery view')
    x1,y1,x2,y2=bounds
    width,height=x2-x1,y2-y1
    mapped=[]
    for box in boxes:
        if not valid_box(box):
            continue
        corners=[]
        for x in (box[0],box[2]):
            for y in (box[1],box[3]):
                if rotation==90:
                    x0,y0=y,height-x
                elif rotation==-90:
                    x0,y0=width-y,x
                elif rotation==0:
                    x0,y0=x,y
                else:
                    raise ValueError('Unsupported recovery view')
                corners.append((max(0.,min(width,x0))+x1,max(0.,min(height,y0))+y1))
        result=[min(p[0] for p in corners),min(p[1] for p in corners),
                max(p[0] for p in corners),max(p[1] for p in corners),*box[4:]]
        if valid_box(result):
            mapped.append(result)
    return mapped


@dataclass
class _Anchor:
    box: tuple
    timestamp: float
    rotation: int = 0
    last_attempt: float = -math.inf


class PoseRecovery:
    MAX_AGE = 2.
    MAX_REGIONS = 2
    MAX_ANCHORS = 8
    VIEWS = (0,90,-90)

    def __init__(self):
        self._anchors=[]
        self._shape=None
        self._timestamp=None
        self._counts=deque(maxlen=128)
        self._count_run=None
        self.views=[]
        self.boxes=[]

    @staticmethod
    def region(box,shape):
        height,width=shape[:2]
        cx,cy=(box[0]+box[2])/2,(box[1]+box[3])/2
        half=max(32.,max(box[2]-box[0],box[3]-box[1])*.9)
        return (max(0,math.floor(cx-half)),max(0,math.floor(cy-half)),
                min(width,math.ceil(cx+half)),min(height,math.ceil(cy+half)))

    def recover(self,current,timestamp,shape,infer_view,global_detections=()):
        self.views,self.boxes=[],[]
        if not math.isfinite(timestamp) or timestamp<0:
            raise ValueError('Invalid recovery timestamp')
        if self._timestamp is not None and timestamp<=self._timestamp:
            return tuple(current)
        if tuple(shape[:2])!=self._shape:
            self._anchors=[]
            self._counts.clear()
            self._count_run=None
            self._shape=tuple(shape[:2])
        self._timestamp=timestamp
        self._anchors=[a for a in self._anchors if 0<=timestamp-a.timestamp<=self.MAX_AGE]
        accepted=[p for p in current if supported_pose(p,shape)]
        self._counts=deque(((t,n) for t,n in self._counts if 0<=timestamp-t<=self.MAX_AGE),maxlen=128)
        count=len(accepted)
        if count>1:
            if (self._count_run is None or self._count_run[0]!=count
                    or timestamp-self._count_run[3]>.3):
                self._count_run=(count,timestamp,1,timestamp)
            else:
                n,start,samples,_=self._count_run
                self._count_run=(n,start,samples+1,timestamp)
        else:
            self._count_run=None
        stable_count=(count if self._count_run is not None and self._count_run[2]>=3
                      and timestamp-self._count_run[1]>=.2-1e-9 else min(count,1))
        expected=max([stable_count,*(n for _,n in self._counts)])
                                                                             
                                                                            
                                                                          
        remaining=max(0,expected-len(accepted))
        global_boxes=[box for box in global_detections if valid_box(box)
                      and len(box)>=5 and math.isfinite(box[4]) and .25<=box[4]<=1]

        def global_support(person):
            overlap,index=max(((iou(person.xyxy,box),i) for i,box in enumerate(global_boxes)),
                              default=(0.,None))
            return index if overlap>=.3 else None

                                                                           
                                                                               
                                                                                 
        occupied={index for person in accepted if (index:=global_support(person)) is not None}
        claimed=set()
        for person in accepted:
            matches=[(iou(person.xyxy,a.box),i) for i,a in enumerate(self._anchors) if i not in claimed]
            overlap,index=max(matches,default=(0.,None))
            if overlap>=.2:
                anchor=self._anchors[index]
                anchor.box,anchor.timestamp=tuple(person.xyxy),timestamp
                claimed.add(index)
            else:
                self._anchors.append(_Anchor(tuple(person.xyxy),timestamp))
                claimed.add(len(self._anchors)-1)
        missing=sorted((a for i,a in enumerate(self._anchors) if i not in claimed),
                       key=lambda a:(a.last_attempt,-a.timestamp))[:self.MAX_REGIONS]
        for anchor in missing:
            if remaining==0:
                break
            bounds=self.region(anchor.box,shape)
            x1,y1,x2,y2=bounds
            angle=anchor.rotation
            view_shape=(x2-x1,y2-y1,3) if angle else (y2-y1,x2-x1,3)
            proposals,detections=infer_view(bounds,angle)
            verified=verify_people(proposals,detections,view_shape)
            mapped=[]
            for person in verified:
                box=restore_view_boxes([person.xyxy],bounds,angle)
                if box:
                    mapped.append(replace(person,xyxy=tuple(box[0]),
                                          keypoints=restore_view_points(person.keypoints,bounds,angle)))
            boxes=restore_view_boxes(detections,bounds,angle)
            mapped=verify_people(mapped,boxes,shape)
            duplicate_support=sum(global_support(p) in occupied for p in mapped)
            compatible=[p for p in mapped if iou(p.xyxy,anchor.box)>=.1
                        and global_support(p) not in occupied
                        and not any(same_body(p,other) for other in accepted)]
            person=max(compatible,key=lambda p:(iou(p.xyxy,anchor.box),p.confidence),default=None)
            anchor.last_attempt=timestamp
            self.views.append({'crop':bounds,'rotation':angle,'recovered':person is not None,
                               'seed_age':timestamp-anchor.timestamp,
                               'duplicate_global_support':duplicate_support})
            self.boxes.extend(boxes)
            if person is not None:
                accepted.append(person)
                remaining-=1
                support=global_support(person)
                if support is not None:
                    occupied.add(support)
                anchor.box,anchor.timestamp=tuple(person.xyxy),timestamp
            else:
                anchor.rotation=self.VIEWS[(self.VIEWS.index(angle)+1)%len(self.VIEWS)]
        self._anchors=sorted(self._anchors,key=lambda a:a.timestamp,reverse=True)[:self.MAX_ANCHORS]
        if accepted:
                                                                            
                                                                         
                                                                           
                                                                            
                                                                             
                                                                              
            self._counts.append((timestamp,min(len(accepted),expected)))
        return tuple(accepted)
