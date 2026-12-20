"""Shared geometry vocabulary for "upright / lying / horizontal" decisions.

One import source for every aspect-ratio and torso-angle cutoff that used to be
scattered as literals across ``fall_engine``, ``temporal_risk``,
``temporal_transformer`` and ``temporal_gate``. The engine's ``FallConfig`` stays
the production authority for decisions the engine makes; the constants below
document the single place each threshold lives so tuning changes one file.

Semantics are NOT all identical — a scheduler risk heuristic and a confirmation
gate legitimately disagree. The mapping below states which value belongs to
which decision and where drift duplicated one decision with two numbers.

Aspect ratio is width/height of the person box (larger = more horizontal).
Angles are torso tilt from vertical in degrees (larger = more horizontal).
"""

                                                       
                                                                          
                                                                             
                                   
LYING_ASPECT = 1.5

                                                                
                                                        
                                             
                                                                           
                                                                 
RISK_UPRIGHT_ASPECT = 0.90
TRANSFORMER_UPRIGHT_ASPECT = 1.0

                                                            
                                                                              
                                                                      
RISK_LYING_ASPECT = 1.20

                       
                                                                            
                                                                 
                                                                         
                                                                                
RISK_POSE_UPRIGHT_ANGLE = 30.0
RISK_POSE_HORIZONTAL_ANGLE = 50.0

                                   
                                                            
                                                                           
                                                 
RISK_MIN_TORSO_FRACTION = 0.05

                                                    
                                                                      
                                                                  
RISK_ASSOCIATION_MAX_DISTANCE = 1.2
