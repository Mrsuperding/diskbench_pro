from fastapi import APIRouter, Depends, HTTPException, status, BackgroundTasks
from sqlalchemy.orm import Session
from typing import List, Optional, Dict, Any
from datetime import datetime

from core.database import get_db
from core.security import get_current_user, get_admin_user
from core.websocket import socket_manager
from models.user import User
from models.task import Task, TaskNode, IOPerformanceData, IOStatData, TaskLog
from models.case import TestCase
from models.node import Node, NodePartition
from schemas.task import (
    TaskCreate, 
    TaskUpdate, 
    TaskResponse, 
    TaskListResponse,
    TaskNodeResponse,
    TaskStatusUpdate,
    TaskNodeStatusUpdate,
    IOPerformanceDataCreate,
    IOStatDataCreate,
    TaskLogCreate,
    TaskCloneRequest,
    TaskStatistics
)
from services.task_service import TaskService

router = APIRouter()

@router.get("/", response_model=List[TaskListResponse])
async def get_tasks(
    skip: int = 0,
    limit: int = 100,
    status_filter: Optional[str] = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """获取任务列表"""
    query = db.query(Task)
    
    # 普通用户只能看到自己的任务和公开任务
    if current_user.role != "admin":
        query = query.filter(
            (Task.created_by == current_user.id) | (Task.is_public == True)
        )
    
    # 状态筛选
    if status_filter:
        query = query.filter(Task.status == status_filter)
    
    tasks = query.offset(skip).limit(limit).all()
    
    # 添加节点数量信息
    result = []
    for task in tasks:
        node_count = db.query(TaskNode).filter(
            TaskNode.task_id == task.id
        ).count()
        
        task_data = {
            **task.to_dict(),
            "test_case_name": task.test_case.case_name if task.test_case else "Unknown",
            "node_count": node_count
        }
        result.append(task_data)
    
    return result

@router.get("/{task_id}", response_model=TaskResponse)
async def get_task(
    task_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """获取任务详情"""
    task = db.query(Task).filter(Task.id == task_id).first()
    if not task:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="任务不存在"
        )
    
    # 权限检查
    if current_user.role != "admin" and task.created_by != current_user.id and not task.is_public:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="无权访问此任务"
        )
    
    return task

@router.post("/", response_model=TaskResponse)
async def create_task(
    task_data: TaskCreate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """创建任务"""
    # 检查任务名称是否已存在
    if db.query(Task).filter(Task.task_name == task_data.task_name).first():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="任务名称已存在"
        )
    
    # 检查测试用例是否存在
    test_case = db.query(TestCase).filter(TestCase.id == task_data.test_case_id).first()
    if not test_case:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="测试用例不存在"
        )
    
    # 权限检查 - 测试用例
    if current_user.role != "admin" and test_case.created_by != current_user.id and not test_case.is_public:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="无权使用此测试用例"
        )
    
    # 检查节点是否存在且有权限
    for node_id in task_data.node_ids:
        node = db.query(Node).filter(Node.id == node_id).first()
        if not node:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"节点 {node_id} 不存在"
            )
        
        if current_user.role != "admin" and node.created_by != current_user.id and not node.is_public:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"无权使用节点 {node_id}"
            )
        
        # 检查分区映射
        if node_id not in task_data.partition_mappings:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"节点 {node_id} 缺少分区映射"
            )
        
        partition_id = task_data.partition_mappings[node_id]
        partition = db.query(NodePartition).filter(
            NodePartition.id == partition_id,
            NodePartition.node_id == node_id
        ).first()
        
        if not partition:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"节点 {node_id} 的分区 {partition_id} 不存在"
            )
    
    # 创建任务
    db_task = Task(
        task_name=task_data.task_name,
        description=task_data.description,
        created_by=current_user.id,
        test_case_id=task_data.test_case_id,
        is_public=task_data.is_public
    )
    
    db.add(db_task)
    db.commit()
    db.refresh(db_task)
    
    # 创建任务节点关联
    for node_id in task_data.node_ids:
        db_task_node = TaskNode(
            task_id=db_task.id,
            node_id=node_id,
            partition_id=task_data.partition_mappings[node_id]
        )
        db.add(db_task_node)
    
    db.commit()
    
    return db_task

@router.put("/{task_id}", response_model=TaskResponse)
async def update_task(
    task_id: int,
    task_update: TaskUpdate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """更新任务"""
    task = db.query(Task).filter(Task.id == task_id).first()
    if not task:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="任务不存在"
        )
    
    # 权限检查
    if current_user.role != "admin" and task.created_by != current_user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="无权修改此任务"
        )
    
    # 检查名称冲突（如果修改了名称）
    if task_update.task_name and task_update.task_name != task.task_name:
        if db.query(Task).filter(Task.task_name == task_update.task_name).first():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="任务名称已存在"
            )
    
    # 更新字段
    update_data = task_update.dict(exclude_unset=True)
    for field, value in update_data.items():
        setattr(task, field, value)
    
    db.commit()
    db.refresh(task)
    
    return task

@router.delete("/{task_id}")
async def delete_task(
    task_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """删除任务"""
    task = db.query(Task).filter(Task.id == task_id).first()
    if not task:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="任务不存在"
        )
    
    # 权限检查
    if current_user.role != "admin" and task.created_by != current_user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="无权删除此任务"
        )
    
    # 只能删除未运行的任务
    if task.status == "running":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="无法删除正在运行的任务"
        )
    
    db.delete(task)
    db.commit()
    
    return {"message": "任务删除成功"}

@router.post("/{task_id}/start")
async def start_task(
    task_id: int,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """启动任务"""
    task = db.query(Task).filter(Task.id == task_id).first()
    if not task:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="任务不存在"
        )
    
    # 权限检查
    if current_user.role != "admin" and task.created_by != current_user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="无权操作此任务"
        )
    
    # 检查任务状态
    if task.status == "running":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="任务已在运行中"
        )
    
    if task.status == "completed":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="任务已完成，无法重新启动"
        )
    
    # 更新任务状态
    task.status = "running"
    task.start_time = datetime.utcnow()
    task.end_time = None
    task.duration = 0
    
    # 更新任务节点状态
    task_nodes = db.query(TaskNode).filter(TaskNode.task_id == task_id).all()
    for task_node in task_nodes:
        task_node.status = "running"
        task_node.start_time = datetime.utcnow()
        task_node.end_time = None
        task_node.duration = 0
    
    db.commit()
    
    # 记录日志
    log_entry = TaskLog(
        task_id=task_id,
        log_level="info",
        message=f"任务 {task.task_name} 已启动",
        source="system"
    )
    db.add(log_entry)
    db.commit()
    
    # 后台执行任务
    task_service = TaskService(db, socket_manager)
    background_tasks.add_task(task_service.execute_task, task_id)
    
    # WebSocket通知
    await socket_manager.broadcast_to_task(str(task_id), "task_started", {
        "task_id": task_id,
        "task_name": task.task_name,
        "status": "running",
        "start_time": task.start_time.isoformat()
    })
    
    return {"message": "任务启动成功", "task_id": task_id}

@router.post("/{task_id}/stop")
async def stop_task(
    task_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """停止任务"""
    task = db.query(Task).filter(Task.id == task_id).first()
    if not task:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="任务不存在"
        )
    
    # 权限检查
    if current_user.role != "admin" and task.created_by != current_user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="无权操作此任务"
        )
    
    # 检查任务状态
    if task.status != "running":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="任务未在运行中"
        )
    
    # 更新任务状态
    task.status = "cancelled"
    task.end_time = datetime.utcnow()
    if task.start_time:
        task.duration = int((task.end_time - task.start_time).total_seconds())
    
    # 更新任务节点状态
    task_nodes = db.query(TaskNode).filter(TaskNode.task_id == task_id).all()
    for task_node in task_nodes:
        if task_node.status == "running":
            task_node.status = "cancelled"
            task_node.end_time = datetime.utcnow()
            if task_node.start_time:
                task_node.duration = int((task_node.end_time - task_node.start_time).total_seconds())
    
    db.commit()
    
    # 记录日志
    log_entry = TaskLog(
        task_id=task_id,
        log_level="info",
        message=f"任务 {task.task_name} 已停止",
        source="system"
    )
    db.add(log_entry)
    db.commit()
    
    # WebSocket通知
    await socket_manager.broadcast_to_task(str(task_id), "task_stopped", {
        "task_id": task_id,
        "task_name": task.task_name,
        "status": "cancelled",
        "end_time": task.end_time.isoformat(),
        "duration": task.duration
    })
    
    return {"message": "任务停止成功", "task_id": task_id}

@router.post("/{task_id}/clone", response_model=TaskResponse)
async def clone_task(
    task_id: int,
    clone_data: TaskCloneRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """克隆任务"""
    original_task = db.query(Task).filter(Task.id == task_id).first()
    if not original_task:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="任务不存在"
        )
    
    # 权限检查
    if current_user.role != "admin" and original_task.created_by != current_user.id and not original_task.is_public:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="无权访问此任务"
        )
    
    # 检查新名称是否已存在
    if db.query(Task).filter(Task.task_name == clone_data.new_name).first():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="任务名称已存在"
        )
    
    # 创建克隆任务
    cloned_task = Task(
        task_name=clone_data.new_name,
        description=f"克隆自: {original_task.task_name}\n{original_task.description or ''}",
        created_by=current_user.id,
        test_case_id=original_task.test_case_id,
        is_public=False
    )
    
    db.add(cloned_task)
    db.commit()
    db.refresh(cloned_task)
    
    # 克隆任务节点配置
    original_task_nodes = db.query(TaskNode).filter(TaskNode.task_id == task_id).all()
    for task_node in original_task_nodes:
        cloned_task_node = TaskNode(
            task_id=cloned_task.id,
            node_id=task_node.node_id,
            partition_id=task_node.partition_id
        )
        db.add(cloned_task_node)
    
    db.commit()
    
    return cloned_task

@router.get("/{task_id}/nodes", response_model=List[TaskNodeResponse])
async def get_task_nodes(
    task_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """获取任务的节点配置"""
    task = db.query(Task).filter(Task.id == task_id).first()
    if not task:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="任务不存在"
        )
    
    # 权限检查
    if current_user.role != "admin" and task.created_by != current_user.id and not task.is_public:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="无权访问此任务"
        )
    
    task_nodes = db.query(TaskNode).filter(TaskNode.task_id == task_id).all()
    return task_nodes

@router.post("/{task_id}/nodes", response_model=TaskNodeResponse)
async def add_task_node(
    task_id: int,
    task_node_data: TaskNodeCreate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """为任务添加节点"""
    task = db.query(Task).filter(Task.id == task_id).first()
    if not task:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="任务不存在"
        )
    
    # 权限检查
    if current_user.role != "admin" and task.created_by != current_user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="无权修改此任务"
        )
    
    # 检查节点是否存在且有权限
    node = db.query(Node).filter(Node.id == task_node_data.node_id).first()
    if not node:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="节点不存在"
        )
    
    if current_user.role != "admin" and node.created_by != current_user.id and not node.is_public:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="无权使用此节点"
        )
    
    # 检查分区是否存在
    partition = db.query(NodePartition).filter(
        NodePartition.id == task_node_data.partition_id,
        NodePartition.node_id == task_node_data.node_id
    ).first()
    
    if not partition:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="分区不存在"
        )
    
    # 检查是否已存在
    existing = db.query(TaskNode).filter(
        TaskNode.task_id == task_id,
        TaskNode.node_id == task_node_data.node_id
    ).first()
    
    if existing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="该节点已添加到任务中"
        )
    
    # 创建任务节点
    db_task_node = TaskNode(
        task_id=task_id,
        node_id=task_node_data.node_id,
        partition_id=task_node_data.partition_id
    )
    
    db.add(db_task_node)
    db.commit()
    db.refresh(db_task_node)
    
    return db_task_node

@router.delete("/{task_id}/nodes/{node_id}")
async def remove_task_node(
    task_id: int,
    node_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """从任务中移除节点"""
    task = db.query(Task).filter(Task.id == task_id).first()
    if not task:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="任务不存在"
        )
    
    # 权限检查
    if current_user.role != "admin" and task.created_by != current_user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="无权修改此任务"
        )
    
    # 检查任务状态
    if task.status == "running":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="无法修改正在运行的任务"
        )
    
    task_node = db.query(TaskNode).filter(
        TaskNode.task_id == task_id,
        TaskNode.node_id == node_id
    ).first()
    
    if not task_node:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="任务节点不存在"
        )
    
    db.delete(task_node)
    db.commit()
    
    return {"message": "任务节点移除成功"}

# 性能数据相关接口
@router.post("/{task_id}/performance-data")
async def add_performance_data(
    task_id: int,
    task_node_id: int,
    performance_data: IOPerformanceDataCreate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """添加性能数据（内部使用）"""
    task = db.query(Task).filter(Task.id == task_id).first()
    if not task:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="任务不存在"
        )
    
    task_node = db.query(TaskNode).filter(
        TaskNode.id == task_node_id,
        TaskNode.task_id == task_id
    ).first()
    
    if not task_node:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="任务节点不存在"
        )
    
    db_performance = IOPerformanceData(
        task_node_id=task_node_id,
        **performance_data.dict()
    )
    
    db.add(db_performance)
    db.commit()
    db.refresh(db_performance)
    
    return db_performance

@router.get("/{task_id}/performance-data")
async def get_performance_data(
    task_id: int,
    start_time: Optional[datetime] = None,
    end_time: Optional[datetime] = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """获取任务性能数据"""
    task = db.query(Task).filter(Task.id == task_id).first()
    if not task:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="任务不存在"
        )
    
    # 权限检查
    if current_user.role != "admin" and task.created_by != current_user.id and not task.is_public:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="无权访问此任务"
        )
    
    # 查询性能数据
    query = db.query(IOPerformanceData).join(TaskNode).filter(
        TaskNode.task_id == task_id
    )
    
    if start_time:
        query = query.filter(IOPerformanceData.timestamp >= start_time)
    
    if end_time:
        query = query.filter(IOPerformanceData.timestamp <= end_time)
    
    performance_data = query.order_by(IOPerformanceData.timestamp.asc()).all()
    
    return [data.to_dict() for data in performance_data]

# 日志相关接口
@router.get("/{task_id}/logs")
async def get_task_logs(
    task_id: int,
    log_level: Optional[str] = None,
    limit: int = 1000,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """获取任务日志"""
    task = db.query(Task).filter(Task.id == task_id).first()
    if not task:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="任务不存在"
        )
    
    # 权限检查
    if current_user.role != "admin" and task.created_by != current_user.id and not task.is_public:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="无权访问此任务"
        )
    
    query = db.query(TaskLog).filter(TaskLog.task_id == task_id)
    
    if log_level:
        query = query.filter(TaskLog.log_level == log_level)
    
    logs = query.order_by(TaskLog.created_at.desc()).limit(limit).all()
    
    return [log.to_dict() for log in logs]

@router.post("/{task_id}/logs")
async def add_task_log(
    task_id: int,
    log_data: TaskLogCreate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """添加任务日志"""
    task = db.query(Task).filter(Task.id == task_id).first()
    if not task:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="任务不存在"
        )
    
    # 权限检查
    if current_user.role != "admin" and task.created_by != current_user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="无权操作此任务"
        )
    
    db_log = TaskLog(
        task_id=task_id,
        **log_data.dict()
    )
    
    db.add(db_log)
    db.commit()
    db.refresh(db_log)
    
    return db_log

# 统计接口
@router.get("/statistics/", response_model=TaskStatistics)
async def get_task_statistics(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """获取任务统计信息"""
    query = db.query(Task)
    
    # 普通用户只能看到自己的统计
    if current_user.role != "admin":
        query = query.filter(Task.created_by == current_user.id)
    
    tasks = query.all()
    
    total_tasks = len(tasks)
    running_tasks = sum(1 for task in tasks if task.status == "running")
    completed_tasks = sum(1 for task in tasks if task.status == "completed")
    failed_tasks = sum(1 for task in tasks if task.status == "failed")
    
    # 计算平均持续时间
    completed_task_durations = [task.duration for task in tasks if task.status == "completed" and task.duration > 0]
    avg_duration = sum(completed_task_durations) / len(completed_task_durations) if completed_task_durations else 0
    
    # 总IO操作数
    total_io_ops = sum(task.total_io_ops for task in tasks)
    
    return TaskStatistics(
        total_tasks=total_tasks,
        running_tasks=running_tasks,
        completed_tasks=completed_tasks,
        failed_tasks=failed_tasks,
        avg_duration=avg_duration,
        total_io_ops=total_io_ops
    )